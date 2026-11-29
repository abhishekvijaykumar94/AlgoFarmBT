"""Reusable profile behavior through public commands and the real repository."""
from copy import deepcopy
import json
import os
import unittest
from uuid import uuid4

import test_backtest_definitions as definitions_fixture
import test_walk_forward as fixture
from algoLibs.market_data.types import decode


def cost_profile():
    return dict(model_id='research_bar_next_open_v1',
        scope=dict(venue_id=1,product='spot',quote_currency='USDT'),
        periods=[dict(valid_from=None,valid_to=None,status='research_assumption',
            evidence=dict(source_id='integration-research',sha256=None,observed_at=None,
                          applicability='research',note='Explicit technical test assumptions; not verified venue history.'),
            parameters=dict(fee_rate='0.001',fixed_fee='0',slippage_bps='5',
                            execution_delay_bars=0,liquidity_policy=None))])


def broker_profile():
    config=cost_profile();config['model_id']='angel_quote_v1'
    config['scope'].update(product='equity_delivery',quote_currency='INR')
    config['periods'][0]['parameters']=dict(delivery_rate='0.0001',delivery_min='2',per_order_cap='20',
        intraday_rate='0.0003',futures_fixed='20',options_fixed='20',stt_delivery='0.001',
        stt_intraday='0.00025',stt_futures='0.0001',stt_options='0.0005',exchange_equity='0.0000345',
        exchange_futures='0.00002',exchange_options='0.00053',sebi_rate='0.0000005',gst_rate='0.18',
        stamp_delivery='0.00015',stamp_intraday='0.00003',stamp_futures='0.00002',stamp_options='0.00003',dp_sell='15.93')
    return config


@unittest.skipUnless(os.environ.get('ALGOFARM_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL')
class ProfileTests(unittest.TestCase):
    setUp = fixture.WalkForwardTests.setUp
    inputs = fixture.WalkForwardTests.inputs
    command = definitions_fixture.DefinitionTests.command

    def publish_definition(self,profiles,*options):
        self.inputs();self.database.close()
        refs=self.root/'profile-references.json'
        refs.write_text(json.dumps({kind:dict(key=p['key'],version=p['version']) for kind,p in profiles.items()}))
        key='definition-'+uuid4().hex
        return self.command('definitions','publish','--key',key,'--version',1,'--name','Profile fixture',
            '--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,'--duckdb',self.path,'--profiles',refs,*options)

    def execute_definition(self,saved,name):
        preview=self.root/(name+'-preview');actual=self.root/name
        self.command('momentum','--definition',saved['key'],'--definition-version',saved['version'],
                     '--dry-run','--output',preview)
        self.command('momentum','--definition',saved['key'],'--definition-version',saved['version'],
                     '--resolved-definition',preview/'resolved-definition.json','--output',actual)
        return actual

    def publish_profile(self, config=None, *, kind='execution_cost', key=None, version=1):
        key = key or 'profile-'+uuid4().hex
        path=self.root/(key+'.json')
        path.write_text(json.dumps(config or cost_profile()))
        self.command('definitions','migrate')
        saved=self.command('profiles','publish','--key',key,'--version',version,
                           '--name','Explicit research costs','--kind',kind,'--config',path)
        return saved

    def test_profile_publication_is_retrievable_idempotent_and_immutable(self):
        saved=self.publish_profile()
        shown=self.command('profiles','show','--key',saved['key'],'--version',1)
        self.assertEqual(shown,saved)
        self.assertEqual(shown['configuration']['periods'][0]['parameters']['fee_rate'],'0.001')
        self.assertEqual(self.publish_profile(key=saved['key']),saved)
        changed=cost_profile();changed['periods'][0]['parameters']['fee_rate']='0.002'
        with self.assertRaisesRegex(ValueError,'different content'):
            self.publish_profile(changed,key=saved['key'])
        with self.assertRaises(LookupError):
            self.command('profiles','show','--key',saved['key'],'--version',2)

    def test_unsupported_or_inexact_spot_costs_fail_before_publication(self):
        changes=[lambda c:c.update(model_id='imaginary_fee_engine'),
                 lambda c:c['scope'].update(product='perpetual'),
                 lambda c:c['scope'].update(venue_id=True),
                 lambda c:c.update(password='must-not-be-saved'),
                 lambda c:c['periods'][0]['parameters'].update(fee_rate=0.001),
                 lambda c:c['periods'][0]['parameters'].update(fee_rate='NaN'),
                 lambda c:c['periods'][0]['parameters'].update(fee_cap='20'),
                 lambda c:c['periods'][0]['parameters'].update(slippage_bps='10000'),
                 lambda c:c['periods'][0]['parameters'].update(execution_delay_bars=True),
                 lambda c:c['periods'][0]['parameters'].update(liquidity_policy={})]
        for change in changes:
            config=cost_profile();change(config)
            with self.subTest(config=config),self.assertRaises(ValueError):
                self.publish_profile(config)

    def test_historical_claims_require_evidence_and_nonoverlapping_periods(self):
        changes=[lambda c:c['periods'][0].update(status='verified_historical'),
                 lambda c:c['periods'][0].update(status='current'),
                 lambda c:c['periods'][0]['evidence'].update(note=''),
                 lambda c:c['periods'][0].update(valid_from='2026-01-02T00:00:00Z',valid_to='2026-01-01T00:00:00Z'),
                 lambda c:c['periods'][0].update(valid_from='2026-01-01T00:00:00'),
                 lambda c:c['periods'].append(deepcopy(c['periods'][0]))]
        for change in changes:
            config=cost_profile();change(config)
            with self.subTest(config=config),self.assertRaises(ValueError):
                self.publish_profile(config)
        verified=cost_profile();p=verified['periods'][0]
        p.update(status='verified_historical',valid_from='2020-01-01T00:00:00Z',valid_to='2026-01-01T00:00:00Z')
        p['evidence'].update(source_id='qualified-historical-terms',sha256='a'*64,
                             observed_at='2026-01-02T00:00:00Z',applicability='historical')
        saved=self.publish_profile(verified)
        self.assertEqual(saved['configuration'],verified)
        p['evidence']['applicability']='current'
        with self.assertRaisesRegex(ValueError,'historical'):
            self.publish_profile(verified)

    def test_saved_cost_profile_runs_the_existing_engine_and_replays_offline(self):
        profile=self.publish_profile()
        saved=self.publish_definition(dict(execution_cost=profile))
        actual=self.execute_definition(saved,'profile-run')
        control=self.root/'inline-run'
        self.command('momentum','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,
                     '--duckdb',self.path,'--output',control)
        for name in ('result.json','targets.json','report.json','signals.json'):
            self.assertEqual(decode(json.loads((actual/name).read_text())),decode(json.loads((control/name).read_text())),name)
        frozen=json.loads((actual/'resolved-definition.json').read_text())
        self.assertEqual(frozen['configuration']['profiles']['execution_cost'],profile)
        details=decode(json.loads((actual/'research.json').read_text()))
        self.assertEqual(details['run_details']['context']['profiles']['execution_cost']['content_sha256'],profile['content_sha256'])
        from unittest.mock import patch
        with patch.dict(os.environ,{'postgres_url':''}):
            # Exported definitions must never resolve a profile through the DB again.
            from algoFarmBT.backtests.execute_momentum_backtest import main
            import contextlib,io
            with contextlib.redirect_stdout(io.StringIO()):
                main(['momentum','--definition-file',str(actual/'definition.json'),
                      '--resolved-definition',str(actual/'resolved-definition.json'),'--output',str(self.root/'offline')])
        self.assertEqual((actual/'result.json').read_bytes(),(self.root/'offline/result.json').read_bytes())

    def test_named_venue_rules_supply_precision_and_canonical_instrument_identity(self):
        from algoFarmBT.spot_inputs import QualifiedSpotSource
        config=cost_profile();config['model_id']='spot_instrument_rules_v1'
        sources=QualifiedSpotSource(self.prices).manifest['sources']
        config['periods'][0]['parameters']=dict(instruments=[dict(symbol=symbol,
            instrument_id=next(row['instrument_id'] for row in sources if row['symbol']==symbol),
            lot_size='.001',tick_size='.01',min_notional='0') for symbol in ('BTCUSDT','ETHUSDT','SOLUSDT')])
        venue=self.publish_profile(config,kind='venue_rules')
        saved=self.publish_definition(dict(venue_rules=venue,execution_cost=self.publish_profile()))
        actual=self.execute_definition(saved,'venue-run')
        control=self.root/'venue-control'
        self.command('momentum','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,
                     '--duckdb',self.path,'--output',control)
        self.assertEqual(decode(json.loads((actual/'result.json').read_text())),
                         decode(json.loads((control/'result.json').read_text())))
        self.assertEqual(saved['configuration']['profiles']['venue_rules'],venue)

    def test_quote_caller_uses_saved_broker_parameters_and_existing_portfolio(self):
        from algoFarmBT.backtests.execute_moving_average_backtest import main as quote_command
        from algoLibs.market_data.quotes import QuoteDataSource
        from algoLibs.market_data.types import utc
        from test_spot_inputs import T
        from datetime import timedelta
        from unittest.mock import patch
        from sqlalchemy import URL
        from psycopg.conninfo import conninfo_to_dict
        import contextlib,io
        self.database.initialize(['public.asset','public.instrument','public.venue_instrument','public.md_tick_snapshot'])
        with self.database.transaction(readonly=False) as connection:
            connection.execute("INSERT INTO public.asset(asset_id,symbol,asset_type) VALUES (1,'TEST','EQUITY'),(2,'INR','FIAT')")
            connection.execute("INSERT INTO public.instrument(instrument_id,asset_base_id,asset_quote_id,instrument_class) VALUES (1,1,2,'EQUITY')")
            connection.execute("INSERT INTO public.venue_instrument(venue_id,instrument_id,venue_symbol,asset_class,price_ccy_id) VALUES (1,1,'TEST','equity',2)")
            rows=[]
            for i in range(100):
                stamp=T+timedelta(minutes=5*i);price=200-i if i<45 else 155+3*(i-45)
                rows.append((stamp,1,1,'fixture',str(i),'TEST',price,100,price+1,100,price,stamp))
            connection.executemany('INSERT INTO public.md_tick_snapshot (ts,instrument_id,venue_id,source,source_event_id,symbol,bid_price,bid_volume,ask_price,ask_volume,last_traded_price,recv_ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',rows)
        source=QuoteDataSource(self.client.reader,'public.md_tick_snapshot',{'TEST':(1,1)})
        config=broker_profile();saved=self.publish_profile(config,kind='quote_brokerage')
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        argv=['--start',T.isoformat(),'--end',(T+timedelta(hours=9)).isoformat(),'--symbols','TEST']
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            control=quote_command(argv,data_source=source)
            selected=quote_command(argv+['--broker-profile',saved['key'],'--broker-profile-version','1',
                '--output',str(self.root/'quote-report')],data_source=source)
        self.assertTrue(selected.trade_log)
        self.assertEqual(selected.portfolio.total_fees,control.portfolio.total_fees)
        self.assertEqual(selected.portfolio.cash,control.portfolio.cash)
        from algoLibs.enum import InstrumentType,TransactionType
        # Worked legacy example: brokerage min 2 + GST .36 + SEBI .0005.
        self.assertEqual(selected.broker.calculate_fees(1000.,TransactionType.LONG,1.,
                         InstrumentType.EQUITY_DELIVERY)['total_fees'],2.36)
        self.assertEqual(json.loads((self.root/'quote-report/broker-profile.json').read_text())['profile'],saved)
        self.assertTrue((self.root/'quote-report/report.xlsx').is_file())
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            replay=quote_command(argv+['--broker-profile-file',str(self.root/'quote-report/broker-profile.json')],data_source=source)
        self.assertEqual(replay.portfolio.cash,selected.portfolio.cash)
        self.assertEqual(replay.portfolio.total_fees,selected.portfolio.total_fees)
        damaged=json.loads((self.root/'quote-report/broker-profile.json').read_text())
        damaged['instruments']['TEST']['instrument_id']=999
        damaged_path=self.root/'wrong-quote-identity.json';damaged_path.write_text(json.dumps(damaged))
        with self.assertRaisesRegex(ValueError,'frozen.*identity'):
            quote_command(argv+['--broker-profile-file',str(damaged_path)],data_source=source)
        config['periods'][0]['parameters']['delivery_min']='3'
        changed=self.publish_profile(config,kind='quote_brokerage',key=saved['key'],version=2)
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            altered=quote_command(argv+['--broker-profile',changed['key'],'--broker-profile-version','2'],data_source=source)
        self.assertEqual(altered.broker.calculate_fees(1000.,TransactionType.LONG,1.,
                         InstrumentType.EQUITY_DELIVERY)['total_fees'],3.54)
        self.assertGreater(altered.portfolio.total_fees,selected.portfolio.total_fees)

    def test_profile_instrument_identity_is_checked_against_the_qualified_source(self):
        config=cost_profile();config['model_id']='spot_instrument_rules_v1'
        config['periods'][0]['parameters']=dict(instruments=[dict(symbol=symbol,
            instrument_id=900+i,lot_size='.001',tick_size='.01',min_notional='0')
            for i,symbol in enumerate(('BTCUSDT','ETHUSDT','SOLUSDT'))])
        profile=self.publish_profile(config,kind='venue_rules')
        with self.assertRaisesRegex(ValueError,'canonical instrument identity'):
            self.publish_definition(dict(venue_rules=profile))

    def test_changed_cost_profile_changes_execution_and_existing_cost_attribution(self):
        baseline=self.publish_definition(dict(execution_cost=self.publish_profile()))
        first=self.execute_definition(baseline,'low-cost')
        config=cost_profile();config['periods'][0]['parameters'].update(fee_rate='0.01',slippage_bps='25')
        expensive=self.publish_definition(dict(execution_cost=self.publish_profile(config)))
        second=self.execute_definition(expensive,'high-cost')
        results=[decode(json.loads((p/'result.json').read_text())) for p in (first,second)]
        self.assertTrue(results[0]['fills'] and results[1]['fills'])
        self.assertGreater(results[1]['total_fees'],results[0]['total_fees'])
        self.assertLess(results[1]['equity'][-1]['equity'],results[0]['equity'][-1]['equity'])
        self.assertNotEqual(results[0]['fills'],results[1]['fills'])
        spec=json.loads(self.spec.read_text())
        for rule in spec['rules']:rule.update(fee_rate='0.01',slippage_bps='25')
        self.spec.write_text(json.dumps(spec));control=self.root/'expensive-inline'
        self.command('momentum','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,'--output',control)
        self.assertEqual(results[1],decode(json.loads((control/'result.json').read_text())))
        reports=[]
        for p,result in zip((first,second),results):
            report=decode(json.loads((p/'report.json').read_text()));reports.append(report)
            self.assertEqual(report['total_fees'],result['total_fees'])
        self.assertGreater(reports[1]['modeled_slippage'],reports[0]['modeled_slippage'])

    def test_profile_scope_and_whole_run_validity_fail_before_execution(self):
        from test_spot_inputs import T,H
        changes=[lambda c:c['scope'].update(quote_currency='USD'),
                 lambda c:c['scope'].update(venue_id=999),
                 lambda c:c['periods'][0].update(valid_to=(T+530*H).isoformat()),
                 lambda c:c['periods'][0].update(valid_from=(T+530*H).isoformat())]
        for change in changes:
            config=cost_profile();change(config)
            profile=self.publish_profile(config)
            with self.subTest(config=config),self.assertRaises(ValueError):
                self.publish_definition(dict(execution_cost=profile))
        config=cost_profile();first=config['periods'][0];first['valid_to']=(T+532*H).isoformat()
        second=deepcopy(first);second.update(valid_from=first['valid_to'],valid_to=None)
        second['parameters']['fee_rate']='0.002';config['periods'].append(second)
        profile=self.publish_profile(config)
        with self.assertRaisesRegex(ValueError,'in-run rule changes'):
            self.publish_definition(dict(execution_cost=profile))

    def test_explicit_overrides_cannot_replace_frozen_profile_costs(self):
        saved=self.publish_definition(dict(execution_cost=self.publish_profile()))
        overrides=self.root/'overrides.json'
        overrides.write_text(json.dumps(dict(options=dict(execution_delay_bars=2))))
        destination=self.root/'invalid-preview'
        with self.assertRaisesRegex(ValueError,'profile parameters'):
            self.command('momentum','--definition',saved['key'],'--definition-version',1,
                         '--overrides',overrides,'--dry-run','--output',destination)
        self.assertFalse(destination.exists())

    def test_liquidity_profile_supplies_existing_policy_and_delay_without_inline_cost_options(self):
        self.inputs()
        from algoFarmBT.liquidity_inputs import qualify_liquidity
        liquidity=self.root/'liquidity';qualify_liquidity(self.root,self.prices,liquidity,availability_lag_seconds=2)
        config=cost_profile();config['model_id']='research_lagged_volume_v1'
        policy=dict(max_participation='0.1',impact_coefficient_bps='1',max_age_seconds=7200)
        config['periods'][0]['parameters'].update(liquidity_policy=policy,execution_delay_bars=1)
        profile=self.publish_profile(config)
        with self.assertRaisesRegex(ValueError,'required together'):
            self.publish_definition(dict(execution_cost=profile))
        saved=self.publish_definition(dict(execution_cost=profile),'--liquidity',liquidity)
        actual=self.execute_definition(saved,'liquid-profile')
        spec=json.loads(self.spec.read_text());spec['execution_profile']='research_lagged_volume_v1'
        self.spec.write_text(json.dumps(spec))
        policy_path=self.root/'liquidity-policy.json';policy_path.write_text(json.dumps(policy))
        control=self.root/'liquid-control'
        from algoFarmBT.backtests.execute_momentum_backtest import run_momentum
        run_momentum(self.prices,self.spec,self.recipe,control,liquidity_path=liquidity,
                     liquidity_policy=policy,execution_delay_bars=1)
        self.assertEqual(decode(json.loads((actual/'result.json').read_text())),decode(json.loads((control/'result.json').read_text())))

    def test_profile_repository_publication_is_concurrent_and_database_immutable(self):
        saved=self.publish_profile()
        from concurrent.futures import ThreadPoolExecutor
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL,text
        from sqlalchemy.exc import DBAPIError
        from algoLibs.dao import DataRepository
        from algoLibs.dao.sql_alchemy.sql_alchemy_client_manager import SqlAlchemyClientManager
        from algoLibs.dao.sql_alchemy_models.backtest_profile_model import BacktestProfileRecord as Record
        from algoLibs.dao.query.backtest_profile_query import BacktestProfileQuery
        from algoLibs.data_objects.backtest_profile_object import BacktestProfileObject
        from algoLibs.data_objects.repository_info import RepositoryInfo
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        manager=SqlAlchemyClientManager(URL.create('postgresql+psycopg',username=db['user'],
            host=db['host'],port=int(db['port']),database=db['dbname']))
        self.addCleanup(manager.engine.dispose)
        repo=DataRepository(sql_alchemy_client_manager=manager)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:repo.save(BacktestProfileObject(saved),RepositoryInfo(cache_domain=False)),range(4)))
        self.assertEqual(results,[saved]*4)
        for operation in ('update','delete','truncate'):
            with self.subTest(operation=operation),self.assertRaisesRegex(DBAPIError,'immutable'):
                if operation=='update':manager.update_data(Record,[Record.key==saved['key']],{'name':'Changed'})
                elif operation=='delete':manager.delete_data(Record,[Record.key==saved['key']])
                else:
                    with manager.engine.begin() as connection:connection.execute(text('TRUNCATE backtest.profile_version'))
        self.assertEqual(repo.query(BacktestProfileQuery(saved['key'],1)),saved)

    def test_quote_profile_rejects_wrong_or_missing_canonical_product_and_currency_before_execution(self):
        from algoFarmBT.backtests.execute_moving_average_backtest import main as quote_command
        from algoLibs.market_data.quotes import QuoteDataSource
        from test_spot_inputs import T,H
        self.database.initialize(['public.asset','public.instrument','public.venue_instrument'])
        with self.database.transaction(readonly=False) as connection:
            connection.execute("INSERT INTO public.asset(asset_id,symbol,asset_type) VALUES (1,'BTC','CRYPTO'),(2,'USDT','CRYPTO'),(3,'INR','FIAT'),(4,'TEST','EQUITY')")
            connection.execute("INSERT INTO public.instrument(instrument_id,asset_base_id,asset_quote_id,instrument_class) VALUES (1,1,2,'SPOT')")
            connection.execute("INSERT INTO public.venue_instrument(venue_id,instrument_id,venue_symbol,asset_class,price_ccy_id) VALUES (1,1,'BTCUSDT','spot',2)")
        profile=self.publish_profile(broker_profile(),kind='quote_brokerage')
        path=self.root/'broker-envelope.json';path.write_text(json.dumps(profile))
        source=QuoteDataSource(self.client.reader,'public.md_tick_snapshot',{'BTCUSDT':(1,1)})
        # Actual native metadata reader and repository visitors, not a claimed
        # product copied out of the selected broker profile.
        updates=[[],
            ["UPDATE public.venue_instrument SET asset_class='equity'"],
            ["UPDATE public.instrument SET asset_base_id=4, instrument_class='EQUITY'"],
            ["UPDATE public.instrument SET asset_quote_id=3", "UPDATE public.venue_instrument SET price_ccy_id=3",
             "UPDATE public.asset SET asset_type='CRYPTO' WHERE asset_id=3"],
            ["UPDATE public.venue_instrument SET price_ccy_id=NULL"]]
        for i,statements in enumerate(updates):
            with self.database.transaction(readonly=False) as connection:
                for statement in statements:connection.execute(statement)
            destination=self.root/('invalid-quote-'+str(i))
            with self.subTest(i=i),self.assertRaisesRegex(ValueError,'equity|currency|metadata'):
                quote_command(['--start',T.isoformat(),'--end',(T+H).isoformat(),'--symbols','BTCUSDT',
                    '--broker-profile-file',str(path),'--output',str(destination)],data_source=source)
            self.assertFalse(destination.exists())


if __name__=='__main__':
    unittest.main()
