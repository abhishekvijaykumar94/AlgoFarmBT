"""Short capital behavior through the ordinary options command and artifacts."""
from decimal import Decimal as D
from datetime import timedelta
import unittest
import test_options as fixture

T=fixture.T

def policy():
    return dict(model_id='research_option_stress_cash_v1',admitted_short_rights=['call','put'],naked_risk='declared_stress_only',opening_multiplier='1',maintenance_multiplier='.75',minimum_cash_per_contract='100',stress_up_fraction='.20',stress_down_fraction='.20',stress_addon_fraction='.05',premium_treatment='restrict_gross_open_proceeds',offset_policy='none',maintenance_schedule='every_available_event',maintenance_action='reduce_only_and_liquidate',liquidation_priority='long_sales_then_short_covers_symbol',liquidation_delay_seconds=1,close_funding='cash_only',settlement_funding='negative_cash_records_debt',missing_state_policy='retain_last_known_incomplete',applicability='research_assumption')

class ShortOptionTests(unittest.TestCase):
    run_options=fixture.OptionTests.run_options
    read=fixture.OptionTests.read

    def setUp(self):
        fixture.OptionTests.setUp(self)
        self.spec['capital_policy']=policy()
        self.targets[0]['contracts']='-1'

    def test_short_premium_is_restricted_and_round_trip_uses_the_same_account(self):
        out=self.run_options();result=self.read(out,'result.json')
        self.assertEqual((result['final_cash'],result['realised_pnl'],result['total_fees']),(D('9778'),D('-222'),D('2')))
        self.assertEqual([(f['side'],f['quantity_after'],f['notional']) for f in result['fills']],[('sell',D('-1'),D('190')),('buy',D('0'),D('410'))])
        entry=next(s for s in result['capital_history'] if s['time']==T+timedelta(seconds=1))
        self.assertEqual((entry['cash'],entry['restricted_cash'],entry['available_cash'],entry['opening_requirement'],entry['maintenance_requirement'],entry['liabilities'],entry['nav']),(D('10189'),D('2691'),D('7498'),D('2500'),D('1875'),D('200'),D('9989')))
        self.assertEqual(result['capital_history'][-1]['restricted_cash'],D('0'))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_partial_cover_releases_only_remaining_exposure_and_credit(self):
        self.targets[0]['contracts']='-2';self.targets[1]['contracts']='-1'
        out=self.run_options();r=self.read(out,'result.json');capital=r['capital_history'][-1]
        self.assertEqual((r['final_cash'],r['realised_pnl'],dict(r['final_quantities'])['CALL'],dict(r['final_cost_basis'])['CALL'],r['equity'][-1]['equity']),(D('9968'),D('-221.50'),D('-1'),D('189.50'),D('9568')))
        self.assertEqual((capital['restricted_proceeds'],capital['opening_requirement'],capital['restricted_cash'],capital['available_cash'],capital['liabilities']),(D('190'),D('2500'),D('2691'),D('7277'),D('400')))
        self.assertEqual(self.read(out,'report.json')['unrealised_pnl'],D('-210.50'))

    def test_opening_capital_and_fee_rejections_are_atomic(self):
        for name,cash,fee in [('capital','2501','1'),('fees','3000','500')]:
            with self.subTest(name=name):
                self.spec.update(initial_cash=cash,fixed_fee=fee)
                r=self.read(self.run_options(name),'result.json')
                self.assertEqual((r['final_cash'],r['total_fees'],r['fills'],dict(r['final_quantities'])['CALL']),(D(cash),D('0'),[],D('0')))
                self.assertEqual(r['orders'][0]['reason'],'insufficient_opening_capital')
                self.assertTrue(all(s['restricted_cash']==0 for s in r['capital_history']))

    def test_long_short_transitions_require_a_real_flattening_fill(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['end']=fixture.stamp(10)
        self.spec['contracts'][0].update(expiry=fixture.stamp(20),settlement_time=fixture.stamp(20))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.instrument SET expiry_ts=? WHERE instrument_id=1',[T+timedelta(seconds=20)])
            for i in range(5,11):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=i),T+timedelta(seconds=i),i,T+timedelta(seconds=4)])
        db.close()
        self.targets=[dict(id=name,symbol='CALL',time=fixture.stamp(2*i),earliest_execution=fixture.stamp(2*i+1),expires_at=fixture.stamp(2*i+2),contracts=q) for i,(name,q) in enumerate([('long','1'),('invalid-reversal','-1'),('flatten','0'),('short','-1'),('cover','0')])]
        r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('10156'),D('156'),D('4')))
        self.assertEqual([f['quantity_after'] for f in r['fills']],[D(1),D(0),D(-1),D(0)])
        self.assertEqual(next(o['reason'] for o in r['orders'] if o['id']=='invalid-reversal'),'reversal_requires_exit')

    def test_short_cash_settlement_releases_proceeds_and_posts_signed_payoff(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.targets=self.targets[:1];self.spec.update(end=fixture.stamp(12),settlement_fee='2')
        for fixing,cash,pnl in [('99','10187','187'),('103','9887','-113')]:
            with self.subTest(fixing=fixing):
                db=DuckDBDatabase(self.dbpath,read_only=False)
                with db.transaction(readonly=False) as c:
                    c.execute('DELETE FROM public.md_delivery_price')
                    c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,?)',[T+timedelta(seconds=10),fixing])
                db.close();out=self.run_options('settlement-'+fixing);r=self.read(out,'result.json')
                self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees'],dict(r['final_quantities'])['CALL']),(D(cash),D(pnl),D('3'),D('0')))
                self.assertEqual((r['capital_history'][-1]['restricted_cash'],r['capital_history'][-1]['liabilities']),(D('0'),D('0')))
                self.assertEqual((r['lifecycle'][0]['quantity'],r['lifecycle'][0]['payoff']),(D('-1'),D('0') if fixing=='99' else D('-300')))
                self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_maintenance_shock_liquidates_only_at_a_later_executable_quote(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=19.9,ask_px=20.1,mark_px=20 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=120,ask_px=120,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('1178'),D('-1822'),D('2')))
        self.assertEqual([f['time'] for f in r['fills']],[T+timedelta(seconds=1),T+timedelta(seconds=3)])
        self.assertEqual(r['status'],'completed_restricted')
        breach=next(e for e in r['capital_events'] if e['kind']=='maintenance_breach')
        self.assertEqual((breach['time'],breach['cash'],breach['maintenance_cash']),(T+timedelta(seconds=2),D('3189'),D('3941')))
        self.assertTrue(any(e['kind']=='liquidation_filled' for e in r['capital_events']))

    def test_missing_liquidation_size_preserves_the_short_obligation(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=19.9,ask_px=20.1,mark_px=20 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET ask_qty=0 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=120,ask_px=120,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((len(r['fills']),r['final_cash'],dict(r['final_quantities'])['CALL'],r['equity'][-1]['equity']),(1,D('3189'),D('-1'),D('1189')))
        self.assertEqual(r['status'],'incomplete')
        self.assertTrue(any(e['kind']=='liquidation_unfilled' and e['reason']=='insufficient_size' for e in r['capital_events']))

    def test_unfunded_short_settlement_preserves_negative_cash_as_debt(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec.update(initial_cash='3000',end=fixture.stamp(12));self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,300)',[T+timedelta(seconds=10)])
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['equity'][-1]['equity'],dict(r['final_quantities'])['CALL']),(D('-16811'),D('-19811'),D('-16811'),D('0')))
        self.assertEqual(r['status'],'insolvent')
        self.assertEqual((r['capital_history'][-1]['cash_debt'],r['capital_history'][-1]['restricted_cash'],r['capital_history'][-1]['nav']),(D('16811'),D('0'),D('-16811')))
        debt=next(o for o in r['obligations'] if o['kind']=='cash_debt')
        self.assertEqual((debt['amount'],debt['included_in_cash']),(D('16811'),True))
        self.assertLess(self.read(out,'report.json')['net_return'],D('-1'))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_unpayable_cover_retains_position_liability_and_funding_shortfall(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=199.9,ask_px=200.1,mark_px=200 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=300,ask_px=300,mark_px=300 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['status'],len(r['fills']),r['final_cash'],dict(r['final_quantities'])['CALL'],r['equity'][-1]['equity']),('insolvent',1,D('3189'),D('-1'),D('-16811')))
        obligation=next(o for o in r['obligations'] if o['kind']=='liquidation')
        self.assertEqual((obligation['required_cash'],obligation['cash_shortfall']),(D('20011'),D('16822')))
        self.assertEqual(r['capital_history'][-1]['liabilities'],D('20000'))

    def test_missing_market_state_keeps_last_known_liability_and_marks_nav_incomplete(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=19.9,ask_px=20.1,mark_px=20 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('DELETE FROM live.quote WHERE instrument_id=1 AND ts>?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=120,ask_px=120,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();out=self.run_options();r=self.read(out,'result.json');state=r['capital_history'][-1]
        self.assertEqual((r['status'],len(r['fills']),dict(r['final_quantities'])['CALL'],r['final_cash']),('incomplete',1,D('-1'),D('3189')))
        self.assertEqual((state['liabilities'],state['nav'],state['current_nav'],state['inputs_complete'],state['buying_power']),(D('2000'),D('1189'),None,False,D('0')))
        report=self.read(out,'report.json')
        self.assertEqual((report['current_nav'],report['net_pnl'],report['last_known_net_pnl']),(None,None,D('-1811')))
        self.assertEqual(report['valuation_policy'],'last_known_option_mark_incomplete')
        self.assertTrue(r['obligations'])
        research=self.read(out,'research.json');path=research['equity_path'][-1]
        self.assertEqual((path['valuation_complete'],path['current_equity'],path['last_known_equity']),(False,None,D('1189')))
        self.assertEqual((research['performance']['daily'][0]['valuation_complete'],research['performance']['daily'][0]['net_return']),(False,None))
        self.assertFalse(research['performance']['drawdown']['valuation_complete'])
        import openpyxl
        workbook=openpyxl.load_workbook(out/'report.xlsx',read_only=True)
        try:
            rows=workbook['Summary Stats'].iter_rows(values_only=True);headers=next(rows);row=dict(zip(headers,next(rows)))
            self.assertEqual((row['net_return'],row['complete_sampling']),('N/A',False))
            self.assertFalse(row['valuation_complete'])
            self.assertEqual(row['last_known_net_pnl'],-1811)
            self.assertEqual(row['periodic_sharpe'],'N/A')
        finally:workbook.close()

    def test_real_long_liquidation_can_reduce_existing_settlement_debt(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec.update(initial_cash='3000',end=fixture.stamp(12))
        other=dict(self.spec['contracts'][0],symbol='OTHER',instrument_id=3,underlying_id=4,strike='10',expiry=fixture.stamp(20),settlement_time=fixture.stamp(20));self.spec['contracts'].append(other)
        self.targets=[self.targets[0],dict(self.targets[0],id='other-entry',symbol='OTHER',contracts='1')]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,underlying_instrument_id,option_type,strike,expiry_ts,exercise_style,contract_size,lot_size,tick_size,asset_quote_id,settle_ccy_id) VALUES (3,'OPTION',4,'call',10,?,'european',100,1,.01,10,10)",[T+timedelta(seconds=20)])
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (3,1,'OTHER',100,1,.01,10)")
            c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,asset_quote_id,settle_ccy_id) VALUES (4,'EQUITY',10,10)")
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,price_ccy_id) VALUES (4,1,'OTHER_UNDERLYING',10)")
            for i in range(5,13):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=i),T+timedelta(seconds=i),i,T+timedelta(seconds=4)])
            for i in range(13):
                at=T+timedelta(seconds=i)
                for ident,bid,ask,mark in [(3,'.99','1.01','1'),(4,'10','10','10')]:
                    c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,?,1,?,1,?,?,?,?,?,?)',[at,ident,at,i,bid,ask,'0' if ident==3 and i<11 else '10','10',mark])
            c.execute('UPDATE live.quote SET bid_px=199.9,ask_px=200.1,mark_px=200 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=300,ask_px=300,mark_px=300 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,300)',[T+timedelta(seconds=10)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees'],dict(r['final_quantities'])['OTHER']),(D('-16815'),D('-19815'),D('3'),D('0')))
        self.assertTrue(any(f['symbol']=='OTHER' and f['side']=='sell' and f['time']==T+timedelta(seconds=11) for f in r['fills']))
        self.assertEqual(next(o['amount'] for o in r['obligations'] if o['kind']=='cash_debt'),D('16815'))

    def test_saved_short_account_profile_targets_preview_and_replay_use_existing_repository(self):
        import json
        from uuid import uuid4
        from test_backtest_definitions import DefinitionTests
        from test_execution_profiles import cost_profile
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_options('original');command('definitions','migrate')
        profile=cost_profile();profile['model_id']='research_option_stress_cash_account_v1'
        profile['scope'].update(product='option',quote_currency='USD')
        profile['periods'][0]['parameters']=dict(initial_cash='10000',cash_quantum='.01',initial_holdings={},desired_initial_allocations={},capital_policy=policy())
        path=self.root/'account.json';path.write_text(json.dumps(profile));key='short-account-'+uuid4().hex
        published=command('profiles','publish','--kind','account','--key',key,'--version',1,'--name','Research stress account','--config',path)
        self.assertEqual(command('profiles','show','--key',key,'--version',1),published)
        refs=self.root/'refs.json';refs.write_text(json.dumps(dict(account=dict(key=key,version=1))))
        # The immutable account profile supplies the policy, rather than an inline duplicate.
        self.spec.pop('capital_policy');(self.root/'spec.json').write_text(json.dumps(self.spec))
        definition='short-targets-'+uuid4().hex
        saved=command('definitions','publish','--key',definition,'--version',1,'--name','Short targets','--snapshot',original/'market-data','--spec',self.root/'spec.json','--targets',self.root/'targets.json','--profiles',refs)
        self.assertEqual(saved['workflow_kind'],'option_targets')
        exported=self.root/'definition.json';exported.write_text(json.dumps(saved))
        plan=self.root/'plan.json';plan.write_text(json.dumps(dict(schema='chronological-validation-v2')))
        with self.assertRaisesRegex(ValueError,'recipe.*explicit|explicit.*target'):
            command('templates','publish','--key','unsupported-'+uuid4().hex,'--version',1,'--name','Explicit target study','--definition',definition,'--definition-version',1,'--plan',plan)
        for name,flags in [('database',['--definition',definition,'--definition-version',1]),('file',['--definition-file',exported])]:
            preview=self.root/(name+'-preview');out=self.root/name
            command('options',*flags,'--dry-run','--output',preview)
            self.assertFalse((preview/'result.json').exists())
            command('options',*flags,'--resolved-definition',preview/'resolved-definition.json','--output',out)
            self.assertEqual(self.read(out,'result.json'),self.read(original,'result.json'))
            self.assertEqual(self.read(out,'research.json')['run_details']['context']['profiles']['account'],published)
        # Replay is independent of the original DB and exported definition locators.
        self.dbpath.unlink();replayed=self.run_options('replayed',replay=self.root/'database')
        self.assertEqual(self.read(replayed,'result.json'),self.read(original,'result.json'))
        self.assertEqual(self.read(replayed,'research.json'),self.read(self.root/'database','research.json'))

    def test_capital_evidence_is_exposed_in_canonical_reports_workbook_and_registry(self):
        import json
        import openpyxl
        from test_backtest_definitions import DefinitionTests
        self.targets[0]['contracts']='-2';self.targets[1]['contracts']='-1'
        out=self.run_options();r=self.read(out,'result.json');research=self.read(out,'research.json')
        evidence=research['sections']['option_capital']
        self.assertEqual(evidence['history'],r['capital_history'])
        self.assertEqual(evidence['policy']['model_id'],'research_option_stress_cash_v1')
        self.assertEqual(evidence['status'],'completed')
        summary=self.read(out,'report.json')
        self.assertEqual((summary['restricted_cash'],summary['available_cash'],summary['opening_requirement'],summary['maintenance_requirement'],summary['liabilities']),(D('2691'),D('7277'),D('2500'),D('1875'),D('400')))
        checks=research['run_details']['reconciliation']
        self.assertEqual((checks['observations_checked'],checks['max_nav_residual'],checks['max_pnl_residual'],checks['max_capital_residual']),(5,D(0),D(0),D(0)))
        workbook=openpyxl.load_workbook(out/'report.xlsx',read_only=True)
        try:self.assertTrue({'Option Capital','Capital Events','Capital Policy','Option Obligations'}<=set(workbook.sheetnames))
        finally:workbook.close()
        receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json')))
        command=lambda *args:DefinitionTests.command(self,*args)
        before=(out/'result.json').read_bytes();command('definitions','migrate');command('runs','reconcile','--receipt',receipt)
        record=command('runs','show','--id',json.loads(receipt.read_text())['record']['run_id'])
        self.assertEqual(record['summary'],json.loads((out/'report.json').read_text()))
        self.assertEqual(record['snapshot']['resolved']['spec']['capital_policy']['model_id'],'research_option_stress_cash_v1')
        self.assertEqual((out/'result.json').read_bytes(),before)

    def test_opening_that_is_already_insolvent_is_rejected_before_any_posting(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET mark_px=200 WHERE instrument_id=1')
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['fills'],r['total_fees'],r['final_cash']),( [],D('0'),D('3000')))
        self.assertEqual(r['orders'][0]['reason'],'insufficient_opening_capital')

    def test_unsupported_or_incomplete_capital_policies_fail_before_account_results(self):
        from copy import deepcopy
        original=deepcopy(self.spec)
        changes=[('missing',lambda p:p.pop('close_funding')),('unknown',lambda p:p.update(model_id='exchange_margin_unknown')),('offset',lambda p:p.update(offset_policy='package_netting')),('naked',lambda p:p.pop('naked_risk')),('unadmitted',lambda p:p.update(admitted_short_rights=['put'])),('wrong_type',lambda p:p.update(liquidation_delay_seconds=True))]
        for name,change in changes:
            self.spec=deepcopy(original);change(self.spec['capital_policy'])
            with self.subTest(name=name),self.assertRaises((ValueError,TypeError)):self.run_options(name)
            self.assertFalse((self.root/name/'result.json').exists())

    def test_restricted_short_proceeds_cannot_fund_another_long_or_collateral_offset(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000'
        self.spec['contracts'].append(dict(self.spec['contracts'][0],symbol='OTHER',venue_id=2))
        self.targets=[self.targets[0],dict(self.targets[1],id='other-entry',symbol='OTHER',contracts='1')]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (1,2,'OTHER',100,1,.01,10)")
            c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) SELECT ts,instrument_id,2,recv_ts,feed_epoch,feed_seq,9.9,10.1,bid_qty,ask_qty,10 FROM live.quote WHERE instrument_id=1')
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((len(r['fills']),r['final_cash'],r['total_fees'],dict(r['final_quantities'])),(1,D('3189'),D('1'),dict(CALL=D('-1'),OTHER=D('0'))))
        self.assertEqual(next(o['reason'] for o in r['orders'] if o['id']=='other-entry'),'insufficient_opening_capital')
        self.assertEqual(r['capital_history'][-1]['available_cash'],D('498'))

    def test_fresh_cover_can_reduce_risk_without_a_current_underlying_quote(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('DELETE FROM live.quote WHERE instrument_id=2 AND ts>?',[T+timedelta(seconds=1)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],len(r['fills']),dict(r['final_quantities'])['CALL']),(D('9778'),2,D('0')))
        self.assertEqual(r['status'],'completed_restricted')

    def test_unpublished_short_settlement_retains_obligation_until_the_fixing_is_available(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.targets=self.targets[:1];self.spec['end']=fixture.stamp(12)
        missing=self.read(self.run_options('unpublished'),'result.json')
        self.assertEqual((missing['status'],dict(missing['final_quantities'])['CALL'],missing['final_cash'],missing['lifecycle']),('incomplete',D('-1'),D('10189'),[]))
        self.assertEqual(missing['capital_history'][-1]['restricted_proceeds'],D('190'))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,103)',[T+timedelta(seconds=12)])
        db.close();late=self.read(self.run_options('late'),'result.json')
        self.assertEqual((late['final_cash'],late['lifecycle'][0]['time'],dict(late['final_quantities'])['CALL']),(D('9889'),T+timedelta(seconds=12),D('0')))
        self.assertTrue(all(dict(e['quantities'])['CALL']==-1 for e in late['equity'] if T+timedelta(seconds=1)<=e['time']<T+timedelta(seconds=12)))

    def test_short_put_settlement_and_frozen_debt_replay_keep_signed_results(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec.update(initial_cash='3000',end=fixture.stamp(12));self.spec['contracts'][0]['right']='put';self.targets=self.targets[:1]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("UPDATE public.instrument SET option_type='put' WHERE instrument_id=1")
            c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,1,1,0)',[T+timedelta(seconds=10)])
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['realised_pnl'],r['lifecycle'][0]['payoff']),('insolvent',D('-6811'),D('-9811'),D('-10000')))
        self.dbpath.unlink();replay=self.run_options('replay',replay=out)
        for name in ('result.json','report.json','research.json'):
            self.assertEqual(self.read(out,name),self.read(replay,name),name)

    def test_new_target_cannot_postpone_an_already_pending_maintenance_liquidation(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets=self.targets[:1]
        self.targets.append(dict(id='replacement-flat',symbol='CALL',time=fixture.stamp(3),earliest_execution=fixture.stamp(4),expires_at=fixture.stamp(5),contracts='0'))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=19.9,ask_px=20.1,mark_px=20 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=120,ask_px=120,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],[f['time'] for f in r['fills']]),(D('1178'),[T+timedelta(seconds=1),T+timedelta(seconds=3)]))
        self.assertEqual(next(o['reason'] for o in r['orders'] if o['id']=='replacement-flat'),'liquidation_already_pending')

    def test_maintenance_executes_long_sales_before_pending_short_covers_to_fund_them(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000'
        self.spec['contracts'].append(dict(self.spec['contracts'][0],symbol='OTHER',venue_id=2))
        self.targets=[self.targets[0],dict(self.targets[0],id='other-entry',symbol='OTHER',contracts='1'),self.targets[1]]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (1,2,'OTHER',100,1,.01,10)")
            c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) SELECT ts,instrument_id,2,recv_ts,feed_epoch,feed_seq,.99,1.01,bid_qty,ask_qty,1 FROM live.quote WHERE instrument_id=1')
            c.execute('UPDATE live.quote SET bid_px=31.49,ask_px=31.51,mark_px=31.5 WHERE instrument_id=1 AND venue_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=120,ask_px=120,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees'],r['status']),(D('33'),D('-2967'),D('4'),'completed_restricted'))
        self.assertEqual([(f['symbol'],f['side'],f['time']) for f in r['fills'][2:]],[('OTHER','sell',T+timedelta(seconds=3)),('CALL','buy',T+timedelta(seconds=3))])


    def test_slower_ordinary_close_cannot_delay_the_capital_liquidation_deadline(self):
        from algoLibs.market_data.duckdb import DuckDBDatabase
        self.spec['initial_cash']='3000';self.targets[1]['earliest_execution']=fixture.stamp(3.5)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=19.9,ask_px=20.1,mark_px=20 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=120,ask_px=120,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['status'],[f['time'] for f in r['fills']]),(D('1178'),'completed_restricted',[T+timedelta(seconds=1),T+timedelta(seconds=3)]))
        self.assertTrue(any(o['id']=='exit' and o['reason']=='maintenance_superseded' for o in r['orders']))


class CapitalProfileCompatibilityTests(unittest.TestCase):
    import test_smile as smile_fixture
    setUp=smile_fixture.SmileTests.setUp
    run_smile=smile_fixture.SmileTests.run_smile
    read=fixture.OptionTests.read

    def test_existing_funded_profile_definition_without_capital_field_remains_loadable(self):
        import json,hashlib
        from uuid import uuid4
        from test_backtest_definitions import DefinitionTests
        from test_execution_profiles import cost_profile
        from algoFarmBT.backtests.definitions import canonical
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate')
        profile=cost_profile();profile['model_id']='funded_option_cash_account_v1';profile['scope'].update(product='option',quote_currency='USD')
        profile['periods'][0]['parameters']=dict(initial_cash='10000',cash_quantum='.01',initial_holdings={},desired_initial_allocations={})
        path=self.root/'profile.json';path.write_text(json.dumps(profile));key='funded-'+uuid4().hex
        command('profiles','publish','--key',key,'--version',1,'--name','Funded','--kind','account','--config',path)
        refs=self.root/'refs.json';refs.write_text(json.dumps(dict(account=dict(key=key,version=1))))
        saved=command('definitions','publish','--key','smile-'+uuid4().hex,'--version',1,'--name','Funded smile','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json','--profiles',refs)
        # This is the pre-28 exported shape: no optional capital field in raw config.
        saved['configuration']['spec'].pop('capital_policy',None)
        saved.pop('content_sha256');saved['content_sha256']=hashlib.sha256(canonical(saved).encode()).hexdigest()
        exported=self.root/'legacy.json';exported.write_text(json.dumps(saved))
        result=command('options','--definition-file',exported,'--dry-run','--output',self.root/'preview')
        self.assertEqual(fixture.decode(result)['status'],'preview')
