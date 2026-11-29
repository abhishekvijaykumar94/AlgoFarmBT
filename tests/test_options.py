"""Funded options via the existing public runner and native repository visitors."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from algoLibs.market_data.duckdb import DuckDBDatabase
from algoLibs.market_data.types import decode
from algoFarmBT.backtests.execute_momentum_backtest import main

T=datetime(2026,1,1,tzinfo=timezone.utc)

def stamp(seconds):return (T+timedelta(seconds=seconds)).isoformat()

class OptionTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.dbpath=self.root/'source.duckdb';self.db=DuckDBDatabase(self.dbpath,read_only=False)
        self.db.initialize(['public.asset','public.instrument','public.venue_instrument','live.quote','public.md_delivery_price'])
        with self.db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,underlying_instrument_id,option_type,strike,expiry_ts,exercise_style,contract_size,lot_size,tick_size) VALUES (1,'OPTION',2,'call',100,?,'european',100,1,.01)",[T+timedelta(seconds=10)])
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size) VALUES (1,1,'CALL',100,1,.01)")
            c.execute("INSERT INTO public.asset (asset_id,symbol,asset_type) VALUES (10,'USD','fiat')")
            c.execute('UPDATE public.instrument SET asset_quote_id=10,settle_ccy_id=10 WHERE instrument_id=1')
            c.execute('UPDATE public.venue_instrument SET price_ccy_id=10 WHERE instrument_id=1')
            c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,asset_quote_id,settle_ccy_id) VALUES (2,'EQUITY',10,10)")
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,price_ccy_id) VALUES (2,1,'UNDERLYING',10)")
            for i in range(5):
                bid,ask,mark=('1.90','2.10','2') if i<2 else ('3.90','4.10','4')
                for ident,b,a,m in ((1,bid,ask,mark),(2,'100','100','100')):
                    c.execute("INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,?,1,?,1,?,?,?,?,?,?)",[T+timedelta(seconds=i),ident,T+timedelta(seconds=i),i,b,a,'10','10',m])
        self.db.close()
        contract=dict(symbol='CALL',instrument_id=1,venue_id=1,underlying_id=2,underlying_venue_id=1,right='call',strike='100',expiry=stamp(10),settlement_time=stamp(10),style='european',settlement='cash',linearity='linear',multiplier='100',quantity_step='1',tick_size='.01',currency='USD',effective_from=stamp(-100),known_at=stamp(-100))
        self.spec=dict(schema='funded-options-v1',start=stamp(0),end=stamp(4),interval_seconds=1,initial_cash='10000',cash_quantum='.01',quote_currency='USD',contracts=[contract],execution_profile='research_option_quote_fok_v1',fee_rate='0',fixed_fee='1',settlement_fee='0',slippage_bps='0',max_quote_age_seconds=1,assumptions=['Synthetic research economics; no venue fee claim'])
        self.targets=[dict(id='entry',symbol='CALL',time=stamp(0),earliest_execution=stamp(1),expires_at=stamp(2),contracts='1'),dict(id='exit',symbol='CALL',time=stamp(2),earliest_execution=stamp(3),expires_at=stamp(4),contracts='0')]

    def run_options(self,name='run',replay=None):
        spec=self.root/'spec.json';targets=self.root/'targets.json'
        spec.write_text(json.dumps(self.spec));targets.write_text(json.dumps(self.targets))
        args=['options','--output',str(self.root/name)]
        args+=['--replay',str(replay)] if replay else ['--duckdb',str(self.dbpath),'--spec',str(spec),'--targets',str(targets)]
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):main(args)
        return self.root/name

    def read(self,out,name):return decode(json.loads((out/name).read_text()))

    def test_round_trip_uses_contract_multiplier_and_existing_account(self):
        out=self.run_options();result=self.read(out,'result.json')
        self.assertEqual((result['final_cash'],result['realised_pnl'],result['total_fees']),(Decimal('10178'),Decimal('178'),Decimal('2')))
        self.assertEqual([f['notional'] for f in result['fills']],[Decimal('210'),Decimal('390')])
        self.assertEqual(self.read(out,'report.json')['net_pnl'],Decimal('178'))

    def test_worthless_and_cash_settlement_remove_position_once(self):
        self.targets=self.targets[:1];self.spec['end']=stamp(12)
        for fixing,expected,pnl in [('99','9789','-211'),('103','10089','89')]:
            db=DuckDBDatabase(self.dbpath,read_only=False)
            with db.transaction(readonly=False) as c:
                c.execute('DELETE FROM public.md_delivery_price')
                c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,?)',[T+timedelta(seconds=10),fixing])
            db.close()
            out=self.run_options(name='settle-'+fixing);r=self.read(out,'result.json')
            self.assertEqual((r['final_cash'],r['realised_pnl'],dict(r['final_quantities'])['CALL']),(Decimal(expected),Decimal(pnl),Decimal(0)))
            self.assertEqual(len(r['lifecycle']),1)
            self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_frozen_replay_uses_native_snapshot_without_original_database(self):
        first=self.run_options();self.dbpath.unlink()
        second=self.run_options(name='replayed',replay=first)
        self.assertEqual(self.read(first,'result.json'),self.read(second,'result.json'))
        self.assertEqual(self.read(first,'report.json'),self.read(second,'report.json'))
        self.assertEqual(self.read(first,'research.json'),self.read(second,'research.json'))
        access=self.read(second,'data-access.json')
        self.assertIn('DataRequest.accept',access['route'])

    def test_ambiguous_same_contract_decisions_are_rejected(self):
        self.targets.insert(1,dict(self.targets[0],id='entry-two',contracts='2'))
        with self.assertRaisesRegex(ValueError,'[Uu]niqu|[Aa]mbiguous'):self.run_options()

    def test_conflicting_feeder_multiplier_is_rejected(self):
        db=DuckDBDatabase(self.dbpath,read_only=False);db.initialize(['feeder.instrument_definition'])
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.venue_instrument SET feeder_instrument_id=7 WHERE instrument_id=1')
            c.execute("INSERT INTO feeder.instrument_definition (instrument_id,venue,canonical_id,venue_symbol,contract_multiplier_mantissa,contract_multiplier_exponent,updated_at) VALUES (7,'TEST','1','CALL',5,0,?)",[T-timedelta(days=1)])
        db.close()
        with self.assertRaisesRegex(ValueError,'[Ff]eeder'):self.run_options()

    def test_native_settlement_currency_conflict_is_rejected(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute("UPDATE public.asset SET symbol='EUR' WHERE asset_id=10")
        db.close()
        with self.assertRaisesRegex(ValueError,'[Cc]urrency'):self.run_options()

    def test_invalid_mandatory_held_quote_stops_instead_of_successful_nav(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_px=10 WHERE instrument_id=1 AND ts=?',[T+timedelta(seconds=2)])
        db.close()
        with self.assertRaisesRegex(ValueError,'[Ii]nvalid.*valuation|[Ii]nvalid.*quote'):self.run_options()

    def test_partial_close_retains_correct_remaining_basis_and_nav(self):
        self.targets[0]['contracts']='2';self.targets[1]['contracts']='1'
        r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],dict(r['final_cost_basis'])['CALL'],r['equity'][-1]['equity']),(Decimal('9968'),Decimal('178.50'),Decimal('210.50'),Decimal('10368')))

    def test_late_fixing_is_not_used_at_expiry_and_absent_fixing_fails(self):
        self.targets=self.targets[:1];self.spec['end']=stamp(12)
        with self.assertRaisesRegex(ValueError,'[Uu]npublished'):self.run_options(name='missing')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,103)',[T+timedelta(seconds=12)])
        db.close();r=self.read(self.run_options(name='late'),'result.json')
        self.assertEqual((r['final_cash'],r['lifecycle'][0]['time']),(Decimal('10089'),T+timedelta(seconds=12)))
        self.assertNotIn(T+timedelta(seconds=10),[e['time'] for e in r['equity']])

    def test_future_quotes_do_not_change_earlier_fills(self):
        first=self.read(self.run_options(),'result.json')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_px=30,ask_px=31,mark_px=30.5 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=3)])
        db.close();second=self.read(self.run_options(name='future'),'result.json')
        self.assertEqual(first['fills'][0],second['fills'][0]);self.assertNotEqual(first['final_cash'],second['final_cash'])

    def test_insufficient_cash_and_size_are_rejections_without_fills(self):
        self.spec['initial_cash']='100'
        r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['fills']),(Decimal('100'),[]));self.assertEqual(r['orders'][0]['reason'],'insufficient_cash')
        self.spec['initial_cash']='10000';self.targets[0]['contracts']='20'
        r=self.read(self.run_options(name='size'),'result.json')
        self.assertEqual(r['fills'],[]);self.assertEqual(r['orders'][0]['reason'],'insufficient_size')

    def test_unsupported_products_future_metadata_and_bad_targets_fail(self):
        import copy
        original=copy.deepcopy(self.spec);targets=copy.deepcopy(self.targets)
        cases=[('american',lambda:self.spec['contracts'][0].update(style='american')),('future',lambda:self.spec['contracts'][0].update(known_at=stamp(1))),('currency',lambda:self.spec['contracts'][0].update(currency='EUR')),('short',lambda:self.targets[0].update(contracts='-1')),('increment',lambda:self.targets[0].update(contracts='1.5')),('timing',lambda:self.targets[0].update(earliest_execution=stamp(0)))]
        for name,change in cases:
            self.spec=copy.deepcopy(original);self.targets=copy.deepcopy(targets);change()
            with self.subTest(name=name),self.assertRaises(ValueError):self.run_options(name=name)

    def test_modified_sealed_replay_inputs_are_rejected(self):
        first=self.run_options();(first/'targets.json').write_text('[]')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):self.run_options(name='tampered',replay=first)

    def test_underlying_must_have_valid_known_price_before_execution(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET mark_px=NULL WHERE instrument_id=2 AND ts=?',[T+timedelta(seconds=1)])
        db.close()
        with self.assertRaisesRegex(ValueError,'[Uu]nderlying'):self.run_options()

    def test_adverse_ticks_and_percentage_fees_are_applied_once(self):
        self.spec.update(fee_rate='.01',slippage_bps='100')
        r=self.read(self.run_options(),'result.json')
        self.assertEqual([f['price'] for f in r['fills']],[Decimal('2.13'),Decimal('3.86')])
        self.assertEqual((r['final_cash'],r['total_fees']),(Decimal('10165.01'),Decimal('7.99')))

    @unittest.skipUnless(os.environ.get('ALGOFARM_TEST_POSTGRES_URL'),'Requires isolated PostgreSQL')
    def test_offline_option_receipt_indexes_via_existing_registry_without_rerun(self):
        from test_backtest_definitions import DefinitionTests
        command=lambda *args:DefinitionTests.command(self,*args)
        out=self.run_options();result=(out/'result.json').read_bytes()
        command('definitions','migrate')
        receipts=[p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json'))]
        self.assertEqual(len(receipts),1)
        command('runs','reconcile','--receipt',receipts[0])
        receipt=json.loads(receipts[0].read_text());identifier=receipt['record']['run_id']
        record=command('runs','show','--id',identifier)
        self.assertEqual((record['kind'],record['execution_status'],record['publication_status']),('options','succeeded','published'))
        self.assertEqual(record['summary'],json.loads((out/'report.json').read_text()))
        self.assertEqual(record['data_id'],self.read(out,'data-access.json')['data_id'])
        self.assertEqual((out/'result.json').read_bytes(),result)

    def test_missing_held_marks_and_stale_execution_are_not_filled(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET recv_ts=? WHERE instrument_id=1 AND ts=?',[T+timedelta(seconds=4),T])
        db.close()
        # First available executable packet is still the fresh t1 observation;
        # a late stale packet at t4 cannot rewrite the earlier entry.
        r=self.read(self.run_options(),'result.json')
        self.assertEqual(r['fills'][0]['time'],T+timedelta(seconds=1))
        self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('DELETE FROM live.quote WHERE instrument_id=1 AND ts>?',[T+timedelta(seconds=1)])
        db.close()
        with self.assertRaisesRegex(ValueError,'valuation'):self.run_options(name='missing-held')

    def test_put_cash_settlement_uses_underlying_below_strike(self):
        self.targets=self.targets[:1];self.spec['end']=stamp(12);self.spec['contracts'][0]['right']='put'
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("UPDATE public.instrument SET option_type='put' WHERE instrument_id=1")
            c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,97)',[T+timedelta(seconds=10)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['lifecycle'][0]['payoff']),(Decimal('10089'),Decimal('300')))

    def test_resealed_configuration_cannot_contradict_frozen_option_settings(self):
        import hashlib
        from algoLibs.market_data.types import encode
        out=self.run_options();config=json.loads((out/'config.json').read_text());config['initial_cash']='20000'
        (out/'config.json').write_text(json.dumps(config))
        manifest=self.read(out,'manifest.json');manifest['files']['config.json']=hashlib.sha256((out/'config.json').read_bytes()).hexdigest()
        (out/'manifest.json').write_text(json.dumps(encode(manifest),sort_keys=True,separators=(',',':')))
        (out/'manifest.sha256').write_text(hashlib.sha256((out/'manifest.json').read_bytes()).hexdigest()+'\n')
        with self.assertRaisesRegex(ValueError,'[Ff]rozen|[Ss]ettings'):self.run_options(name='resealed',replay=out)

    def test_delayed_copy_of_decision_observation_cannot_execute_order(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM live.quote WHERE instrument_id=1 AND ts=?',[T+timedelta(seconds=1)])
            c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) SELECT ts,instrument_id,venue_id,?,feed_epoch,feed_seq+100,bid_px,ask_px,bid_qty,ask_qty,mark_px FROM live.quote WHERE instrument_id=1 AND ts=?',[T+timedelta(seconds=1),T])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['fills'],r['final_cash']),( [],Decimal('10000')))
        self.assertEqual(r['orders'][0]['reason'],'pre_decision_quote')

    def test_supplied_feeder_economic_terms_must_agree_with_contract(self):
        db=DuckDBDatabase(self.dbpath,read_only=False);db.initialize(['feeder.instrument_definition'])
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.venue_instrument SET feeder_instrument_id=7 WHERE instrument_id=1')
            c.execute("INSERT INTO feeder.instrument_definition (instrument_id,venue,canonical_id,venue_symbol,contract_multiplier_mantissa,contract_multiplier_exponent,updated_at,expiry_timestamp,underlying_instrument_id,price_scale_exponent,strike,tick_size,step_size,size_scale_exponent) VALUES (7,'TEST','1','CALL',100,0,?,1,999,-2,99999,99,99,0)",[T-timedelta(days=1)])
        db.close()
        with self.assertRaisesRegex(ValueError,'[Ff]eeder'):self.run_options()

    def test_valid_scaled_feeder_terms_pass_and_each_conflict_is_rejected(self):
        self.spec['contracts'][0]['feeder_expiry_unit']='milliseconds'
        db=DuckDBDatabase(self.dbpath,read_only=False);db.initialize(['feeder.instrument_definition'])
        values=dict(expiry_timestamp=1767225610000,underlying_instrument_id=19,price_scale_exponent=-2,strike=10000,tick_size=1,step_size=1,size_scale_exponent=0)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.venue_instrument SET feeder_instrument_id=CASE WHEN instrument_id=1 THEN 7 ELSE 19 END')
            c.execute("INSERT INTO feeder.instrument_definition (instrument_id,venue,canonical_id,venue_symbol,contract_multiplier_mantissa,contract_multiplier_exponent,updated_at) VALUES (7,'TEST','1','CALL',100,0,?)",[T-timedelta(days=1)])
            for field,value in values.items():c.execute('UPDATE feeder.instrument_definition SET '+field+'=?',[value])
        db.close()
        self.assertEqual(self.read(self.run_options(),'result.json')['final_cash'],Decimal('10178'))
        for field,bad in [('expiry_timestamp',1),('underlying_instrument_id',999),('strike',99999),('tick_size',99),('step_size',99),('price_scale_exponent',-3),('size_scale_exponent',-1)]:
            db=DuckDBDatabase(self.dbpath,read_only=False)
            with db.transaction(readonly=False) as c:
                for name,value in values.items():c.execute('UPDATE feeder.instrument_definition SET '+name+'=?',[value])
                c.execute('UPDATE feeder.instrument_definition SET '+field+'=?',[bad])
            db.close()
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,'[Ff]eeder'):self.run_options(name='bad-'+field)

    def test_all_canonical_knowledge_and_listing_lifetimes_are_enforced(self):
        cases=[('public.instrument','created_at',2,T+timedelta(days=1)),('public.instrument','listed_ts',1,T+timedelta(seconds=3)),('public.venue_instrument','listed_ts',1,T+timedelta(seconds=3)),('public.instrument','listed_ts',2,T+timedelta(seconds=3)),('public.venue_instrument','listed_ts',2,T+timedelta(seconds=3)),('public.instrument','delisted_ts',1,T-timedelta(seconds=1))]
        for i,(table,field,ident,time) in enumerate(cases):
            db=DuckDBDatabase(self.dbpath,read_only=False)
            with db.transaction(readonly=False) as c:
                c.execute('UPDATE public.instrument SET created_at=NULL,listed_ts=NULL,delisted_ts=NULL')
                c.execute('UPDATE public.venue_instrument SET listed_ts=NULL,delisted_ts=NULL')
                c.execute('UPDATE '+table+' SET '+field+'=? WHERE instrument_id=?',[time,ident])
            db.close()
            with self.subTest(case=i),self.assertRaisesRegex(ValueError,'metadata|[Ll]ifetime|[Ll]isted'):self.run_options(name='lifetime-'+str(i))

    def test_same_canonical_contract_at_two_venues_settles_independently(self):
        self.spec['end']=stamp(12);self.targets=self.targets[:1]
        self.spec['contracts'].append(dict(self.spec['contracts'][0],symbol='CALL2',venue_id=2))
        self.targets.append(dict(self.targets[0],id='entry2',symbol='CALL2'))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (1,2,'CALL2',100,1,.01,10)")
            c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) SELECT ts,instrument_id,2,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px FROM live.quote WHERE instrument_id=1')
            c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,103),(?,1,2,103)',[T+timedelta(seconds=10),T+timedelta(seconds=10)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],len(r['lifecycle'])),(Decimal('10178'),Decimal('178'),2))
        self.assertEqual(len({e['id'] for e in r['lifecycle']}),2)
        self.assertEqual(dict(r['final_quantities']),{'CALL':Decimal(0),'CALL2':Decimal(0)})
