"""Actual option-plus-underlying accounts through the public CLI and artifacts."""
from datetime import timedelta
from decimal import Decimal as D
import unittest
import test_options as fixture
from algoLibs.market_data.duckdb import DuckDBDatabase

T=fixture.T

def hedge_policy():
    return dict(model_id='option_delta_hedge_v1',delta_convention='spot_delta_per_option_unit',target_net_delta='0',rounding='toward_zero',rebalance_schedule='every_available_event',rebalance_threshold='1',max_observation_age_seconds=1,max_frame_skew_seconds=1,execution_delay_seconds=1,cancel_after_seconds=4,failure_policy='retain_exposure_retry_next_event',price_source='mid',pricing_model='black_scholes_merton',risk_free_rate='0',dividend_yield='0',curve_source='synthetic-flat',curve_observed_at=fixture.stamp(-100),instruments=[dict(symbol='UNDERLYING',instrument_id=2,venue_id=1,product='equity_delivery',currency='USD',multiplier='1',quantity_step='1',tick_size='.01',fee_rate='0',fixed_fee='1',slippage_bps='0',effective_from=fixture.stamp(-100),known_at=fixture.stamp(-100))],financing=dict(model_id='underlying_cash_financing_v1',short_model='reject',borrow_limit_units='0',opening_collateral_fraction='1',maintenance_collateral_fraction='.75',liquidation_delay_seconds=1,borrow_rate_annual='0',funding_rate_annual='0',cash_interest_rate_annual='0',year_basis='act_365f',carry_schedule='every_available_event',borrow_notional_basis='prior_event_mark',cash_interest_basis='positive_cash_balance',unfunded_obligations='negative_cash_records_debt',applicability='research_assumption'))

class DeltaHedgingTests(unittest.TestCase):
    run_options=fixture.OptionTests.run_options
    read=fixture.OptionTests.read
    def setUp(self):
        fixture.OptionTests.setUp(self)
        self.spec.update(end=fixture.stamp(7),hedge_policy=hedge_policy())
        expiry=T+timedelta(days=365);self.spec['contracts'][0].update(right='put',expiry=expiry.isoformat(),settlement_time=expiry.isoformat())
        self.targets[1].update(time=fixture.stamp(3),earliest_execution=fixture.stamp(4),expires_at=fixture.stamp(5))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("UPDATE public.instrument SET option_type='put',expiry_ts=? WHERE instrument_id=1",[expiry])
            c.execute('UPDATE public.instrument SET contract_size=1,lot_size=1,tick_size=.01 WHERE instrument_id=2')
            c.execute('UPDATE public.venue_instrument SET contract_size=1,lot_size=1,tick_size=.01 WHERE instrument_id=2')
            c.execute('UPDATE live.quote SET bid_px=7.91,ask_px=8.01,mark_px=7.96 WHERE instrument_id=1')
            c.execute('UPDATE live.quote SET bid_px=99.99,ask_px=100.01,mark_px=100,bid_qty=1000,ask_qty=1000 WHERE instrument_id=2')
            for i in range(5,8):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=i),T+timedelta(seconds=i),i,T+timedelta(seconds=4)])
        db.close()

    def test_actual_put_fill_drives_delayed_cash_funded_underlying_hedge_and_flatten(self):
        out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('9985.08'),D('-14.92'),D('4')),msg=str([(h['time'],h['reason'],h.get('rounded_quantity')) for h in r['hedge_history']])+str(r['orders']))
        self.assertEqual([(f['symbol'],f['side'],f['quantity'],f['time']) for f in r['fills']],[('CALL','buy',D(1),T+timedelta(seconds=1)),('UNDERLYING','buy',D(46),T+timedelta(seconds=2)),('CALL','sell',D(1),T+timedelta(seconds=4)),('UNDERLYING','sell',D(46),T+timedelta(seconds=5))])
        self.assertEqual(dict(r['final_quantities']),dict(CALL=D(0),UNDERLYING=D(0)))
        entry=next(e for e in r['equity'] if e['time']==T+timedelta(seconds=2))
        self.assertEqual((entry['cash'],entry['holdings_value'],entry['equity']),(D('4596.54'),D('5396'),D('9992.54')))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_unfilled_option_intent_cannot_create_an_underlying_hedge(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET ask_qty=0 WHERE instrument_id=1')
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['fills'],r['final_cash'],r['total_fees']),( [],D('10000'),D(0)))
        self.assertTrue(all(h['option_delta']==0 and 'target' not in h for h in r['hedge_history']))
        self.assertEqual(r['orders'][0]['reason'],'insufficient_size')

    def test_pending_hedge_is_cancelled_when_its_option_position_exits_before_execution(self):
        self.spec['hedge_policy']['execution_delay_seconds']=3
        self.targets[1].update(time=fixture.stamp(2),earliest_execution=fixture.stamp(3),expires_at=fixture.stamp(4))
        out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['total_fees'],dict(r['final_quantities'])['UNDERLYING']),(D('9988'),D('2'),D(0)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=1)),('CALL',T+timedelta(seconds=3))])
        self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']=='hedge_exposure_changed' and o['time']==T+timedelta(seconds=3) for o in r['orders']))

    def test_short_option_margin_cannot_implicitly_authorize_borrowed_underlying(self):
        from test_short_options import policy
        self.spec['capital_policy']=policy();self.spec['contracts'][0]['right']='call'
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute("UPDATE public.instrument SET option_type='call' WHERE instrument_id=1")
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['total_fees'],dict(r['final_quantities'])['UNDERLYING']),(D('9988'),D('2'),D(0)))
        self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']=='underlying_short_borrow_unsupported' for o in r['orders']))
        self.assertEqual([f['symbol'] for f in r['fills']],['CALL','CALL'])

    def test_positive_option_delta_uses_explicit_cash_secured_borrow_in_the_same_account(self):
        self.spec['contracts'][0]['right']='call'
        self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute("UPDATE public.instrument SET option_type='call' WHERE instrument_id=1")
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('9984.94'),D('-15.06'),D('4')))
        self.assertEqual([(f['symbol'],f['side'],f['quantity']) for f in r['fills']],[('CALL','buy',D(1)),('UNDERLYING','sell',D(53)),('CALL','sell',D(1)),('UNDERLYING','buy',D(53))])
        state=next(s for s in r['capital_history'] if s['time']==T+timedelta(seconds=2))
        self.assertEqual((state['cash'],state['restricted_proceeds'],state['opening_requirement'],state['maintenance_requirement'],state['restricted_cash'],state['available_cash'],state['nav']),(D('14496.47'),D('5299.47'),D('5300.53'),D('3975.40'),D('10601'),D('3895.47'),D('9992.47')))
        self.assertEqual((r['capital_history'][-1]['restricted_cash'],dict(r['final_quantities'])['UNDERLYING']),(D(0),D(0)))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_borrow_limit_capital_and_fee_rejections_do_not_post_hedges(self):
        self.spec['contracts'][0]['right']='call'
        self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute("UPDATE public.instrument SET option_type='call' WHERE instrument_id=1")
        db.close()
        for name,cash,limit,fee,reason in [('limit','10000','25','1','underlying_borrow_limit'),('capital','3000','1000','1','insufficient_opening_capital'),('fees','8000','1000','1000','insufficient_opening_capital')]:
            with self.subTest(name=name):
                self.spec['initial_cash']=cash;self.spec['hedge_policy']['financing']['borrow_limit_units']=limit;self.spec['hedge_policy']['instruments'][0]['fixed_fee']=fee
                r=self.read(self.run_options(name),'result.json')
                self.assertEqual((r['final_cash'],r['total_fees'],dict(r['final_quantities'])['UNDERLYING']),(D(cash)-D('12'),D('2'),D(0)))
                self.assertEqual([f['symbol'] for f in r['fills']],['CALL','CALL'])
                self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']==reason for o in r['orders']))
                self.assertTrue(all(s['restricted_proceeds']==0 for s in r['capital_history']))

    def test_long_hedge_cannot_spend_short_option_restricted_capital(self):
        from test_short_options import policy
        self.spec.update(initial_cash='7000',capital_policy=policy());self.spec['contracts'][0]['right']='call';self.targets[0]['contracts']='-1'
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute("UPDATE public.instrument SET option_type='call' WHERE instrument_id=1")
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['total_fees'],[f['symbol'] for f in r['fills']]),(D('6988'),D('2'),['CALL','CALL']))
        self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']=='insufficient_opening_capital' for o in r['orders']))
        entry=next(s for s in r['capital_history'] if s['time']==T+timedelta(seconds=1))
        self.assertEqual((entry['cash'],entry['restricted_cash'],entry['available_cash']),(D('7790'),D('3292'),D('4498')))

    def test_multiplier_lot_rounding_and_threshold_use_underlying_units_once(self):
        self.spec['contracts'][0]['multiplier']='10';self.targets[0]['contracts']='2';self.spec['hedge_policy']['instruments'][0]['quantity_step']='3'
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.instrument SET contract_size=10 WHERE instrument_id=1');c.execute('UPDATE public.venue_instrument SET contract_size=10 WHERE instrument_id=1')
            c.execute('UPDATE public.instrument SET lot_size=3 WHERE instrument_id=2');c.execute('UPDATE public.venue_instrument SET lot_size=3 WHERE instrument_id=2')
        db.close()
        for name,threshold,cash,fees,quantities in [('rounded','1','9993.82','4',[D(2),D(9),D(2),D(9)]),('threshold','10','9996','2',[D(2),D(2)])]:
            with self.subTest(name=name):
                self.spec['hedge_policy']['rebalance_threshold']=threshold;r=self.read(self.run_options(name),'result.json')
                self.assertEqual((r['final_cash'],r['total_fees'],[f['quantity'] for f in r['fills']]),(D(cash),D(fees),quantities))
                observation=next(h for h in r['hedge_history'] if h['time']==T+timedelta(seconds=1))
                self.assertEqual(observation['rounded_quantity'],D(9));self.assertAlmostEqual(float(observation['option_delta']),-9.204,places=2)
                self.assertEqual(observation['reason'],'delta_rebalance' if name=='rounded' else 'below_rebalance_threshold')

    def test_observed_delta_changes_buy_then_reduce_underlying_using_actual_positions(self):
        self.spec['end']=fixture.stamp(10);self.targets[1].update(time=fixture.stamp(6),earliest_execution=fixture.stamp(7),expires_at=fixture.stamp(8))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(8,11):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=i),T+timedelta(seconds=i),i,T+timedelta(seconds=7)])
            c.execute('UPDATE live.quote SET bid_px=21.13,ask_px=21.23,mark_px=21.18 WHERE instrument_id=1 AND ts>=? AND ts<?',[T+timedelta(seconds=3),T+timedelta(seconds=5)])
            c.execute('UPDATE live.quote SET bid_px=79.99,ask_px=80.01,mark_px=80 WHERE instrument_id=2 AND ts>=? AND ts<?',[T+timedelta(seconds=3),T+timedelta(seconds=5)])
            c.execute('UPDATE live.quote SET bid_px=2.09,ask_px=2.19,mark_px=2.14 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=5)])
            c.execute('UPDATE live.quote SET bid_px=119.99,ask_px=120.01,mark_px=120 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=5)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('11840.32'),D('1840.32'),D('6')))
        self.assertEqual([(f['side'],f['quantity'],f['quantity_after'],f['time']) for f in r['fills'] if f['symbol']=='UNDERLYING'],[('buy',D(46),D(46),T+timedelta(seconds=2)),('buy',D(38),D(84),T+timedelta(seconds=4)),('sell',D(69),D(15),T+timedelta(seconds=6)),('sell',D(15),D(0),T+timedelta(seconds=8))])

    def test_causal_daily_cash_interest_reconciles_with_actual_fills_and_native_results(self):
        self.spec.update(end=(T+timedelta(days=7)).isoformat(),interval_seconds=86400,max_quote_age_seconds=86400)
        self.spec['hedge_policy'].update(max_observation_age_seconds=86400,max_frame_skew_seconds=0,execution_delay_seconds=86400,cancel_after_seconds=345600)
        self.spec['hedge_policy']['financing']['cash_interest_rate_annual']='.0365'
        for target,decision,execute,cancel in [(self.targets[0],0,1,2),(self.targets[1],3,4,5)]:target.update(time=(T+timedelta(days=decision)).isoformat(),earliest_execution=(T+timedelta(days=execute)).isoformat(),expires_at=(T+timedelta(days=cancel)).isoformat())
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(1,8):c.execute('UPDATE live.quote SET ts=?,recv_ts=? WHERE ts=?',[T+timedelta(days=i),T+timedelta(days=i),T+timedelta(seconds=i)])
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('9990.45'),D('-9.55'),D('4')))
        self.assertEqual((len(r['financing']),sum((e['cash_interest'] for e in r['financing']),D(0)),sum((e['borrow_cost']+e['funding_cost'] for e in r['financing']),D(0))),(7,D('5.37'),D(0)))
        self.assertEqual((r['financing'][0]['basis']['time'],r['financing'][0]['basis']['cash'],r['financing'][0]['cash_interest']),(T,D('10000'),D('1')))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_unpaid_borrow_and_funding_costs_preserve_debt_and_uncovered_underlying(self):
        self.spec.update(initial_cash='6300',end=(T+timedelta(days=7)).isoformat(),interval_seconds=86400,max_quote_age_seconds=86400);self.spec['contracts'][0]['right']='call'
        self.spec['hedge_policy'].update(max_observation_age_seconds=86400,max_frame_skew_seconds=0,execution_delay_seconds=86400,cancel_after_seconds=345600)
        self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000',borrow_rate_annual='365',funding_rate_annual='.365')
        for target,decision,execute,cancel in [(self.targets[0],0,1,2),(self.targets[1],3,4,5)]:target.update(time=(T+timedelta(days=decision)).isoformat(),earliest_execution=(T+timedelta(days=execute)).isoformat(),expires_at=(T+timedelta(days=cancel)).isoformat())
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("UPDATE public.instrument SET option_type='call' WHERE instrument_id=1")
            for i in range(1,8):c.execute('UPDATE live.quote SET ts=?,recv_ts=? WHERE ts=?',[T+timedelta(days=i),T+timedelta(days=i),T+timedelta(seconds=i)])
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['realised_pnl'],r['total_fees'],r['equity'][-1]['equity']),('insolvent',D('-14927.47'),D('-26525.94'),D('3'),D('-20227.47')))
        self.assertEqual(dict(r['final_quantities']),dict(CALL=D(0),UNDERLYING=D(-53)))
        self.assertEqual((sum((e['borrow_cost'] for e in r['financing']),D(0)),sum((e['funding_cost'] for e in r['financing']),D(0))),(D('26500'),D('13.94')))
        debt=next(o for o in r['obligations'] if o['kind']=='cash_debt')
        self.assertEqual((debt['amount'],debt['included_in_cash']),(D('14927.47'),True));self.assertTrue(all(ref.startswith('financing-') for ref in debt['source_event_ids']))
        self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']=='insufficient_cash' for o in r['orders']))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')
        self.dbpath.unlink();replayed=self.run_options('debt-replay',replay=out)
        for name in ('result.json','hedge.json','report.json','research.json'):self.assertEqual(self.read(replayed,name),self.read(out,name),name)

    def test_missing_underlying_quotes_retain_actual_hedge_and_unknown_current_nav(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('DELETE FROM live.quote WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=3)])
        db.close();out=self.run_options();r=self.read(out,'result.json');report=self.read(out,'report.json')
        self.assertEqual((r['status'],r['final_cash'],r['total_fees'],dict(r['final_quantities'])),('incomplete',D('5386.54'),D('3'),dict(CALL=D(0),UNDERLYING=D(46))))
        self.assertEqual((report['current_nav'],report['net_pnl'],report['last_known_nav']),(None,None,D('9986.54')))
        self.assertEqual([f['symbol'] for f in r['fills']],['CALL','UNDERLYING','CALL'])
        position=next(p for p in r['capital_history'][-1]['positions'] if p['symbol']=='UNDERLYING')
        self.assertEqual((position['quantity'],position['valuation_complete'],position['inputs']['option_quote']['ts']),(D(46),False,T+timedelta(seconds=2)))
        self.assertTrue(any(o['kind']=='liquidation' and o['symbol']=='UNDERLYING' and o['included_in_positions'] for o in r['obligations']))

    def test_future_option_and_underlying_quotes_cannot_rewrite_earlier_hedges(self):
        first=self.read(self.run_options('first'),'result.json')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=21.13,ask_px=21.23,mark_px=21.18 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=79.99,ask_px=80.01,mark_px=80 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=3)])
        db.close();second=self.read(self.run_options('future'),'result.json');cutoff=T+timedelta(seconds=3)
        self.assertEqual([h for h in first['hedge_history'] if h['time']<cutoff],[h for h in second['hedge_history'] if h['time']<cutoff])
        self.assertEqual([f for f in first['fills'] if f['time']<cutoff],[f for f in second['fills'] if f['time']<cutoff])
        self.assertEqual([e for e in first['financing'] if e['time']<cutoff],[e for e in second['financing'] if e['time']<cutoff])
        self.assertNotEqual(first['final_cash'],second['final_cash'])

    def test_rejected_hedge_keeps_actual_exposure_then_retries_at_a_later_quote(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET ask_qty=0 WHERE instrument_id=2 AND ts=?',[T+timedelta(seconds=2)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['total_fees']),(D('9985.08'),D('4')))
        self.assertEqual(next(f['time'] for f in r['fills'] if f['symbol']=='UNDERLYING'),T+timedelta(seconds=3))
        exposure=next(h for h in r['hedge_history'] if h['time']==T+timedelta(seconds=2))
        self.assertEqual(exposure['actual_quantity'],D(0));self.assertLess(exposure['net_delta'],D('-40'))
        mark=next(e for e in r['equity'] if e['time']==T+timedelta(seconds=2));self.assertEqual((mark['cash'],dict(mark['quantities'])['UNDERLYING']),(D('9198'),D(0)))
        self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']=='insufficient_size' for o in r['orders']))

    def test_pending_delayed_hedge_is_not_rescheduled_when_actual_options_are_unchanged(self):
        self.spec['hedge_policy']['execution_delay_seconds']=2
        r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['total_fees']),(D('9985.08'),D('4')))
        self.assertEqual([f['time'] for f in r['fills'] if f['symbol']=='UNDERLYING'],[T+timedelta(seconds=3),T+timedelta(seconds=6)])
        waiting=next(h for h in r['hedge_history'] if h['time']==T+timedelta(seconds=2))
        self.assertEqual((waiting['reason'],waiting['actual_quantity']),('hedge_already_pending',D(0)))
        self.assertEqual(next(o['decision_time'] for o in r['orders'] if o['symbol']=='UNDERLYING' and o['side']=='buy'),T+timedelta(seconds=1))

    def test_saved_hedge_account_profile_pins_policy_numerics_and_replays_offline(self):
        import json
        from uuid import uuid4
        from test_backtest_definitions import DefinitionTests
        from test_execution_profiles import cost_profile
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_options('original');command('definitions','migrate')
        profile=cost_profile();profile.update(model_id='research_hedged_option_account_v1');profile['scope'].update(product='option',quote_currency='USD')
        profile['periods'][0]['parameters']=dict(initial_cash='10000',cash_quantum='.01',initial_holdings={},desired_initial_allocations={},capital_policy=None,hedge_policy=self.spec['hedge_policy'])
        config=self.root/'account.json';config.write_text(json.dumps(profile));key='hedged-'+uuid4().hex
        published=command('profiles','publish','--key',key,'--version',1,'--kind','account','--name','Synthetic hedged account','--config',config)
        self.assertEqual(command('profiles','show','--key',key,'--version',1),published)
        refs=self.root/'refs.json';refs.write_text(json.dumps(dict(account=dict(key=key,version=1))))
        self.spec.pop('hedge_policy');(self.root/'spec.json').write_text(json.dumps(self.spec));definition='hedged-targets-'+uuid4().hex
        saved=command('definitions','publish','--key',definition,'--version',1,'--name','Hedged targets','--snapshot',original/'market-data','--spec',self.root/'spec.json','--targets',self.root/'targets.json','--profiles',refs)
        exported=self.root/'definition.json';exported.write_text(json.dumps(saved))
        for name,flags in [('database',['--definition',definition,'--definition-version',1]),('file',['--definition-file',exported])]:
            preview=self.root/(name+'-preview');out=self.root/name
            command('options',*flags,'--dry-run','--output',preview)
            frozen=json.loads((preview/'resolved-definition.json').read_text())
            self.assertEqual(frozen['pricing_environment'],json.loads((original/'option-settings.json').read_text())['pricing_environment'])
            self.assertEqual(frozen['configuration']['profiles']['account'],published)
            command('options',*flags,'--resolved-definition',preview/'resolved-definition.json','--output',out)
            self.assertEqual(self.read(out,'result.json'),self.read(original,'result.json'))
        from copy import deepcopy
        changed=deepcopy(published['configuration']['periods'][0]['parameters']['hedge_policy']);changed['rebalance_threshold']='2'
        overrides=self.root/'overrides.json';overrides.write_text(json.dumps(dict(spec=dict(hedge_policy=changed))))
        with self.assertRaisesRegex(ValueError,'conflict'):
            command('options','--definition',definition,'--definition-version',1,'--overrides',overrides,'--dry-run','--output',self.root/'changed-policy')
        self.dbpath.unlink();replayed=self.run_options('replayed',replay=self.root/'database')
        for name in ('result.json','hedge.json','report.json','research.json'):self.assertEqual(self.read(replayed,name),self.read(self.root/'database',name),name)

    def test_canonical_hedge_exposure_cost_pnl_and_workbook_are_retained_in_registry(self):
        import json,openpyxl
        from test_backtest_definitions import DefinitionTests
        command=lambda *args:DefinitionTests.command(self,*args)
        out=self.run_options();r=self.read(out,'result.json');research=self.read(out,'research.json');section=research['sections']['hedging']
        self.assertEqual((section['summary']['option_pnl'],section['summary']['hedge_pnl'],section['summary']['financing_pnl'],section['summary']['option_fees'],section['summary']['hedge_fees'],section['summary']['net_pnl_residual']),(D('-12'),D('-2.92'),D(0),D(2),D(2),D(0)))
        self.assertEqual((section['observations'],section['financing']),(r['hedge_history'],r['financing']))
        pending=next(h for h in section['observations'] if h['time']==T+timedelta(seconds=1))
        self.assertLess(pending['residual_delta'],D('-40'));self.assertLess(abs(pending['rounding_residual_delta']),D(1))
        hedged=next(h for h in section['observations'] if h['time']==T+timedelta(seconds=2))
        self.assertEqual(hedged['underlying_greeks']['delta'],D(46));self.assertAlmostEqual(float(hedged['option_greeks']['delta']),-46.02,places=1)
        self.assertEqual(self.read(out,'report.json')['hedge_pnl'],D('-2.92'))
        workbook=openpyxl.load_workbook(out/'report.xlsx',read_only=True)
        try:self.assertTrue({'Hedge Exposure','Hedge Inputs','Hedge Orders','Hedge Fills','Hedge Financing','Hedge PnL','Hedge Policy'}<=set(workbook.sheetnames))
        finally:workbook.close()
        receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json')))
        before=(out/'result.json').read_bytes();command('definitions','migrate');command('runs','reconcile','--receipt',receipt)
        record=command('runs','show','--id',json.loads(receipt.read_text())['record']['run_id'])
        self.assertEqual(record['summary'],json.loads((out/'report.json').read_text()))
        self.assertEqual(record['snapshot']['resolved']['spec']['hedge_policy']['model_id'],'option_delta_hedge_v1')
        self.assertEqual((out/'result.json').read_bytes(),before)

    def test_feature_warmup_history_cannot_earn_cash_interest_before_run_start(self):
        import json,os
        from unittest.mock import patch
        from algoFarmBT.backtests.execute_options import run_options
        self.targets=[];self.spec['hedge_policy']['financing']['cash_interest_rate_annual']='315.36'
        original=self.run_options('history')
        self.spec.update(start=fixture.stamp(2),end=fixture.stamp(4))
        config=self.root/'fold-spec.json';targets=self.root/'empty-targets.json';config.write_text(json.dumps(self.spec));targets.write_text('[]')
        out=self.root/'fold'
        with patch.dict(os.environ,{'postgres_url':''}):run_options(config,targets,out,native_snapshot_path=original/'market-data',history_start=T)
        r=self.read(out,'result.json')
        self.assertEqual((r['equity'][0]['time'],r['equity'][0]['cash'],r['final_cash'],r['realised_pnl']),(T+timedelta(seconds=2),D('10000'),D('10000.20'),D('.20')))
        self.assertEqual([e['time'] for e in r['financing']],[T+timedelta(seconds=3),T+timedelta(seconds=4)])
        self.assertEqual(r['financing'][0]['basis']['time'],T+timedelta(seconds=2))

    def test_unknown_or_incomplete_hedge_and_financing_policies_fail_before_account_results(self):
        from copy import deepcopy
        original=deepcopy(self.spec)
        cases=[('model',lambda p:p.update(model_id='unregistered_hedger')),('missing',lambda p:p.pop('failure_policy')),('units',lambda p:p.update(delta_convention='notional_delta')),('future',lambda p:p.update(curve_observed_at=fixture.stamp(1))),('timing',lambda p:p.update(execution_delay_seconds=True)),('finance',lambda p:p['financing'].update(model_id='research_option_stress_cash_v1')),('cost',lambda p:p['financing'].pop('borrow_rate_annual')),('borrow',lambda p:p['financing'].update(short_model='implicit_unlimited')),('offset',lambda p:p['financing'].update(offset_policy='net_options')),('product',lambda p:p['instruments'][0].update(product='inverse_future')),('multiplier',lambda p:p['instruments'][0].update(multiplier='100')),('currency',lambda p:p['instruments'][0].update(currency='EUR')),('knowledge',lambda p:p['instruments'][0].update(known_at=fixture.stamp(1)))]
        for name,change in cases:
            with self.subTest(name=name):
                self.spec=deepcopy(original);change(self.spec['hedge_policy'])
                with self.assertRaises((ValueError,TypeError)):self.run_options(name)
                self.assertFalse((self.root/name/'result.json').exists())

    def test_traded_option_requires_a_supported_hedge_underlying_but_reference_only_contract_does_not(self):
        other=dict(self.spec['contracts'][0],symbol='OTHER',instrument_id=3,underlying_id=4);self.spec['contracts'].append(other)
        for target in self.targets:target['symbol']='OTHER'
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,underlying_instrument_id,option_type,strike,expiry_ts,exercise_style,contract_size,lot_size,tick_size,asset_quote_id,settle_ccy_id) VALUES (3,'OPTION',4,'put',100,?,'european',100,1,.01,10,10)",[T+timedelta(days=365)])
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (3,1,'OTHER',100,1,.01,10)")
            c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,contract_size,lot_size,tick_size,asset_quote_id,settle_ccy_id) VALUES (4,'EQUITY',1,1,.01,10,10)")
            c.execute("INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (4,1,'OTHER_UNDERLYING',1,1,.01,10)")
            for old,new in [(1,3),(2,4)]:c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS instrument_id) FROM live.quote WHERE instrument_id=?',[new,old])
        db.close()
        with self.assertRaisesRegex(ValueError,'[Hh]edge.*underlying|underlying.*hedge'):self.run_options('unsupported')
        self.assertFalse((self.root/'unsupported/result.json').exists())
        for target in self.targets:target['symbol']='CALL'
        r=self.read(self.run_options('reference'),'result.json');self.assertEqual(r['final_cash'],D('9985.08'))

    def test_short_option_and_underlying_borrow_reserves_are_separate_in_one_account(self):
        from test_short_options import policy
        self.spec['capital_policy']=policy();self.targets[0]['contracts']='-1'
        self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('9985.08'),D('-14.92'),D('4')))
        self.assertEqual([(f['symbol'],f['side'],f['quantity']) for f in r['fills']],[('CALL','sell',D(1)),('UNDERLYING','sell',D(46)),('CALL','buy',D(1)),('UNDERLYING','buy',D(46))])
        state=next(s for s in r['capital_history'] if s['time']==T+timedelta(seconds=2))
        self.assertEqual((state['restricted_proceeds'],state['opening_requirement'],state['restricted_cash'],state['available_cash']),(D('5390.54'),D('7100.46'),D('12493'),D('2895.54')))
        self.assertEqual(r['capital_history'][-1]['restricted_cash'],D(0))

    def test_underlying_maintenance_uses_later_quotes_and_long_sale_before_short_cover(self):
        self.spec['contracts'][0]['right']='call';self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("UPDATE public.instrument SET option_type='call' WHERE instrument_id=1")
            c.execute('UPDATE live.quote SET bid_px=149.95,ask_px=150.05,mark_px=150 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=249.99,ask_px=250.01,mark_px=250 WHERE instrument_id=2 AND ts>=?',[T+timedelta(seconds=3)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['realised_pnl'],r['total_fees']),('completed_restricted',D('16238.94'),D('6238.94'),D('4')))
        self.assertEqual([(f['symbol'],f['side'],f['time']) for f in r['fills'][2:]],[('CALL','sell',T+timedelta(seconds=4)),('UNDERLYING','buy',T+timedelta(seconds=4))])
        breach=next(e for e in r['capital_events'] if e['kind']=='maintenance_breach')
        self.assertEqual((breach['time'],breach['cash'],breach['maintenance_cash']),(T+timedelta(seconds=3),D('14496.47'),D('15238.37')))
        self.assertEqual(r['capital_history'][-1]['restricted_cash'],D(0))


    def test_underlying_ticks_slippage_and_percentage_fees_apply_once(self):
        self.spec['hedge_policy']['instruments'][0].update(tick_size='.05',slippage_bps='1',fee_rate='.01')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.instrument SET tick_size=.05 WHERE instrument_id=2')
            c.execute('UPDATE public.venue_instrument SET tick_size=.05 WHERE instrument_id=2')
        db.close();out=self.run_options();r=self.read(out,'result.json');hedges=[f for f in r['fills'] if f['symbol']=='UNDERLYING']
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('9889.39'),D('-110.61'),D('96.01')))
        self.assertEqual([(f['price'],f['notional'],f['fee']) for f in hedges],[(D('100.05'),D('4602.30'),D('47.03')),(D('99.95'),D('4597.70'),D('46.98'))])
        summary=self.read(out,'research.json')['sections']['hedging']['summary']
        self.assertEqual((summary['option_pnl'],summary['hedge_pnl']),(D('-12'),D('-98.61')))



    def test_hedge_replay_rejects_a_changed_external_numerical_environment(self):
        import importlib.metadata
        from unittest.mock import patch
        out=self.run_options();before=(out/'result.json').read_bytes();self.dbpath.unlink()
        actual=importlib.metadata.version
        def changed(name):return actual(name)+'-changed' if name=='numpy' else actual(name)
        with patch('importlib.metadata.version',side_effect=changed),self.assertRaisesRegex(ValueError,'[Pp]ricing environment'):
            self.run_options('changed-environment',replay=out)
        self.assertFalse((self.root/'changed-environment/result.json').exists());self.assertEqual((out/'result.json').read_bytes(),before)



    def test_hedge_direction_reversal_flattens_actual_units_before_opening_the_other_side(self):
        from test_short_options import policy
        self.spec.update(end=fixture.stamp(20),capital_policy=policy());self.spec['hedge_policy']['execution_delay_seconds']=3
        self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        entry=self.targets[0]
        self.targets=[dict(entry,id=name,time=fixture.stamp(decision),earliest_execution=fixture.stamp(decision+1),expires_at=fixture.stamp(decision+2),contracts=quantity) for name,decision,quantity in [('long',0,'1'),('flat',5,'0'),('short',7,'-1'),('cover',15,'0')]]
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(8,21):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=i),T+timedelta(seconds=i),i,T+timedelta(seconds=7)])
        db.close();r=self.read(self.run_options(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('9970.16'),D('-29.84'),D('8')))
        self.assertEqual([(f['side'],f['quantity_after'],f['time']) for f in r['fills'] if f['symbol']=='UNDERLYING'],[('buy',D(46),T+timedelta(seconds=4)),('sell',D(0),T+timedelta(seconds=11)),('sell',D(-46),T+timedelta(seconds=14)),('buy',D(0),T+timedelta(seconds=19))])
        reverse=next(h for h in r['hedge_history'] if h['time']==T+timedelta(seconds=8))
        self.assertEqual((reverse['reason'],reverse['target']['quantity']),('flatten_before_reversal',D(0)));self.assertGreater(reverse['net_delta'],D(90))


class HedgeStrategyCallerTests(unittest.TestCase):
    import test_smile as smile_fixture
    setUp=smile_fixture.SmileTests.setUp
    run_smile=smile_fixture.SmileTests.run_smile
    read=fixture.OptionTests.read

    def test_existing_smile_strategy_uses_the_same_hedged_account_and_option_exit_contract(self):
        self.spec['end']=fixture.stamp(6)
        self.spec['hedge_policy']=hedge_policy();self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE public.instrument SET contract_size=1,lot_size=1,tick_size=.01 WHERE instrument_id=2')
            c.execute('UPDATE public.venue_instrument SET contract_size=1,lot_size=1,tick_size=.01 WHERE instrument_id=2')
            c.execute('UPDATE live.quote SET bid_qty=1000,ask_qty=1000 WHERE instrument_id=2')
            c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,6 AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=6),T+timedelta(seconds=6),T+timedelta(seconds=5)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('10391'),D('391'),D('4')))
        self.assertEqual([(f['symbol'],f['side'],f['time']) for f in r['fills']],[('CALL','buy',T+timedelta(seconds=2)),('UNDERLYING','sell',T+timedelta(seconds=3)),('CALL','sell',T+timedelta(seconds=4)),('UNDERLYING','buy',T+timedelta(seconds=5))])
        research=self.read(out,'research.json');self.assertTrue({'smile','hedging'}<=set(research['sections']))
        self.assertEqual((research['sections']['hedging']['summary']['option_pnl'],research['sections']['hedging']['summary']['hedge_pnl']),(D('393'),D('-2')))
