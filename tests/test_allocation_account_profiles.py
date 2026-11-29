"""Allocation/account selections through the existing commands and real visitors."""
import json
import os
import unittest
from copy import deepcopy
from algoLibs.market_data.types import decode
import test_execution_profiles as profile_fixture
import test_backtest_definitions as definitions_fixture
import test_walk_forward as fixture


def allocation_profile():
    config=profile_fixture.cost_profile()
    config['model_id']='long_only_budget_capped_no_redistribution_v1'
    config['periods'][0]['parameters']=dict(symbol_budgets=dict(BTCUSDT='0.50',ETHUSDT='0.25',SOLUSDT='0.25'),
        weight_caps=dict(BTCUSDT='0.50',ETHUSDT='0.25',SOLUSDT='0.25'),rebalance=True)
    return config


def account_profile():
    config=profile_fixture.cost_profile();config['model_id']='cash_spot_account_v1'
    config['periods'][0]['parameters']=dict(initial_cash='1000',cash_quantum='0.01',
                                          initial_holdings={},desired_initial_allocations={})
    return config


def legacy_allocation_profile():
    config=allocation_profile();config['model_id']='legacy_naive_v1'
    config['scope'].update(product='equity_delivery',quote_currency='INR')
    config['periods'][0]['parameters']=dict(cash_buffer='1000',max_tickers=5)
    return config


def legacy_account_profile():
    config=account_profile();config['model_id']='legacy_quote_cash_account_v1'
    config['scope'].update(product='equity_delivery',quote_currency='INR')
    config['periods'][0]['parameters'].update(initial_cash='100000',cash_quantum=None)
    return config


@unittest.skipUnless(os.environ.get('ALGOFARM_TEST_POSTGRES_URL'),'Requires isolated PostgreSQL')
class AllocationAccountTests(unittest.TestCase):
    setUp=fixture.WalkForwardTests.setUp
    inputs=fixture.WalkForwardTests.inputs
    command=definitions_fixture.DefinitionTests.command
    publish_profile=profile_fixture.ProfileTests.publish_profile
    publish_definition=profile_fixture.ProfileTests.publish_definition
    execute_definition=profile_fixture.ProfileTests.execute_definition

    def test_saved_allocation_and_account_run_matches_equivalent_inline_configuration(self):
        allocation=self.publish_profile(allocation_profile(),kind='allocation')
        account=self.publish_profile(account_profile(),kind='account')
        saved=self.publish_definition(dict(allocation=allocation,account=account))
        self.assertEqual(saved['configuration']['recipe']['symbol_budgets'],
                         [['BTCUSDT','0.50'],['ETHUSDT','0.25'],['SOLUSDT','0.25']])
        self.assertEqual(saved['configuration']['spec']['initial_cash'],'1000')
        actual=self.execute_definition(saved,'profile-run')
        inline=json.loads(self.recipe.read_text());inline.update(allocation_profile()['periods'][0]['parameters'])
        self.recipe.write_text(json.dumps(inline))
        control=self.root/'inline-run'
        self.command('momentum','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,
                     '--duckdb',self.path,'--output',control)
        for name in ('result.json','targets.json','target-timing.jsonl','report.json','signals.json'):
            if name.endswith('jsonl'):
                self.assertEqual((actual/name).read_bytes(),(control/name).read_bytes(),name)
            else:
                self.assertEqual(decode(json.loads((actual/name).read_text())),decode(json.loads((control/name).read_text())),name)

    def test_preview_and_report_distinguish_signal_budgets_from_opening_holdings(self):
        config=account_profile();config['periods'][0]['parameters'].update(initial_cash='2000',cash_quantum='0.10')
        account=self.publish_profile(config,kind='account')
        allocation=self.publish_profile(allocation_profile(),kind='allocation')
        saved=self.publish_definition(dict(account=account,allocation=allocation))
        actual=self.execute_definition(saved,'cash-only')
        frozen=json.loads((actual/'resolved-definition.json').read_text())
        setup=frozen['allocation_account']
        self.assertEqual(setup['signal_budgets'],dict(BTCUSDT='0.50',ETHUSDT='0.25',SOLUSDT='0.25'))
        self.assertEqual(setup['initial_cash'],'2000')
        self.assertEqual(setup['cash_quantum'],'0.10')
        self.assertEqual(setup['desired_initial_allocations'],{})
        self.assertEqual(setup['initial_holdings'],{})
        self.assertEqual(setup['initialization'],'cash_only_no_starting_positions_v1')
        report=decode(json.loads((actual/'research.json').read_text()))
        self.assertEqual(report['run_details']['context']['allocation_account'],setup)
        result=decode(json.loads((actual/'result.json').read_text()))
        self.assertEqual(result['spec']['initial_cash'],2000)
        # Existing independent ledger audit covers every actual fill and position.
        from spot_ledger_audit import audit_run
        from algoFarmBT.spot_inputs import QualifiedSpotSource
        bars={(b.symbol,b.start):b for batch in QualifiedSpotSource(self.prices) for b in batch}
        self.assertGreater(audit_run(actual,bars)['fills'],0)

    def test_unsupported_allocation_and_account_requests_fail_before_publication(self):
        allocation_changes=[lambda c:c.update(model_id='risk_parity_v1'),
            lambda c:c['periods'][0]['parameters']['symbol_budgets'].update(BTCUSDT='0.75'),
            lambda c:c['periods'][0]['parameters']['weight_caps'].update(ETHUSDT='0.50'),
            lambda c:c['periods'][0]['parameters']['weight_caps'].update(BTCUSDT='-0.1'),
            lambda c:c['periods'][0]['parameters']['symbol_budgets'].update(BTCUSDT=0.50),
            lambda c:c['periods'][0]['parameters'].update(rebalance='false'),
            lambda c:c['periods'][0]['parameters'].update(max_tickers=5)]
        account_changes=[lambda c:c.update(model_id='margin_account_v1'),
            lambda c:c['periods'][0]['parameters'].update(initial_cash='0'),
            lambda c:c['periods'][0]['parameters'].update(initial_cash='NaN'),
            lambda c:c['periods'][0]['parameters'].update(initial_cash=1000.0),
            lambda c:c['periods'][0]['parameters'].update(cash_quantum='0'),
            lambda c:c['periods'][0]['parameters'].update(initial_cash='1000.001'),
            lambda c:c['periods'][0]['parameters'].update(borrowing=True)]
        for kind,factory,changes in [('allocation',allocation_profile,allocation_changes),('account',account_profile,account_changes)]:
            for change in changes:
                config=factory();change(config)
                with self.subTest(kind=kind,config=config),self.assertRaises(ValueError):
                    self.publish_profile(config,kind=kind)

    def test_upfront_holdings_or_desired_initial_allocations_are_explicitly_rejected(self):
        for field,value in [('initial_holdings',{'BTCUSDT':{'quantity':'1','cost_basis':'100'}}),
                            ('desired_initial_allocations',{'BTCUSDT':'0.50'})]:
            config=account_profile();config['periods'][0]['parameters'][field]=value
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'unsupported.*not holdings'):
                self.publish_profile(config,kind='account')

    def quote_source(self):
        from test_spot_inputs import T
        from datetime import timedelta
        from algoLibs.market_data.quotes import QuoteDataSource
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
        return QuoteDataSource(self.client.reader,'public.md_tick_snapshot',{'TEST':(1,1)})

    def test_quote_caller_uses_existing_naive_allocation_and_replays_frozen_account_setup(self):
        from algoFarmBT.backtests.execute_moving_average_backtest import main as quote_command
        from test_spot_inputs import T,H
        from unittest.mock import patch
        from sqlalchemy import URL
        from psycopg.conninfo import conninfo_to_dict
        import contextlib,io
        source=self.quote_source()
        profiles=dict(allocation=self.publish_profile(legacy_allocation_profile(),kind='allocation'),
                      account=self.publish_profile(legacy_account_profile(),kind='account'))
        refs=self.root/'quote-profile-refs.json'
        refs.write_text(json.dumps({kind:dict(key=p['key'],version=p['version']) for kind,p in profiles.items()}))
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        argv=['--start',T.isoformat(),'--end',(T+9*H).isoformat(),'--symbols','TEST']
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            control=quote_command(argv,data_source=source)
            selected=quote_command(argv+['--profiles',str(refs),'--output',str(self.root/'quote-selected')],data_source=source)
        self.assertTrue(selected.trade_log)
        self.assertEqual(selected.portfolio.cash,control.portfolio.cash)
        self.assertEqual(selected.portfolio.total_fees,control.portfolio.total_fees)
        self.assertEqual(selected.portfolio.initial_cash,100000)
        from decimal import Decimal
        self.assertEqual(selected.allocation_strategy.get_portfolio_allocation(100000),Decimal('0.2'))
        frozen=json.loads((self.root/'quote-selected/allocation-account.json').read_text())
        self.assertEqual(frozen['profiles'],profiles)
        self.assertEqual(frozen['resolved']['initial_holdings'],{})
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            replay=quote_command(argv+['--setup-file',str(self.root/'quote-selected/allocation-account.json')],data_source=source)
        self.assertEqual(replay.portfolio.cash,selected.portfolio.cash)
        self.assertEqual(replay.portfolio.total_fees,selected.portfolio.total_fees)
        altered_allocation=legacy_allocation_profile();altered_allocation['periods'][0]['parameters'].update(cash_buffer='500',max_tickers=10)
        altered_account=legacy_account_profile();altered_account['periods'][0]['parameters']['initial_cash']='20000'
        altered=dict(allocation=self.publish_profile(altered_allocation,kind='allocation'),
                     account=self.publish_profile(altered_account,kind='account'))
        refs.write_text(json.dumps({kind:dict(key=p['key'],version=p['version']) for kind,p in altered.items()}))
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            changed=quote_command(argv+['--profiles',str(refs)],data_source=source)
        self.assertEqual(changed.portfolio.initial_cash,20000)
        self.assertEqual(changed.allocation_strategy.get_portfolio_allocation(20000),Decimal('0.1'))
        self.assertEqual(changed.allocation_strategy.get_portfolio_allocation(500),0)
        self.assertNotEqual(changed.trade_log[0].quantity,selected.trade_log[0].quantity)

    def test_profile_owned_allocation_and_account_cannot_be_replaced_by_overrides(self):
        profiles=dict(allocation=self.publish_profile(allocation_profile(),kind='allocation'),
                      account=self.publish_profile(account_profile(),kind='account'))
        saved=self.publish_definition(profiles)
        changes=[dict(recipe=dict(rebalance=False)),dict(spec=dict(initial_cash='2000')),
                 dict(recipe=dict(symbol_budgets=dict(BTCUSDT='0.25',ETHUSDT='0.25',SOLUSDT='0.25'),
                                  weight_caps=dict(BTCUSDT='0.25',ETHUSDT='0.25',SOLUSDT='0.25')))]
        for i,change in enumerate(changes):
            path=self.root/'override.json';path.write_text(json.dumps(change))
            destination=self.root/('invalid-'+str(i))
            with self.assertRaisesRegex(ValueError,'profile parameters'):
                self.command('momentum','--definition',saved['key'],'--definition-version',1,
                             '--overrides',path,'--dry-run','--output',destination)
            self.assertFalse(destination.exists())

    def test_legacy_parameters_and_cross_caller_profile_models_are_validated(self):
        cases=[('allocation',legacy_allocation_profile,dict(cash_buffer='-1')),
               ('allocation',legacy_allocation_profile,dict(max_tickers=0)),
               ('allocation',legacy_allocation_profile,dict(max_tickers=5.0)),
               ('allocation',legacy_allocation_profile,dict(rebalance=True)),
               ('account',legacy_account_profile,dict(cash_quantum='0.01')),
               ('account',legacy_account_profile,dict(initial_holdings={'TEST':'1'}))]
        for kind,factory,change in cases:
            config=factory();config['periods'][0]['parameters'].update(change)
            with self.subTest(kind=kind,change=change),self.assertRaises(ValueError):
                self.publish_profile(config,kind=kind)
        legacy=self.publish_profile(legacy_allocation_profile(),kind='allocation')
        with self.assertRaisesRegex(ValueError,'incompatible'):
            self.publish_definition(dict(allocation=legacy))


if __name__=='__main__':unittest.main()
