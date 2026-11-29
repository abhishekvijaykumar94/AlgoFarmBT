"""Long/short packages through the ordinary public option application."""
from datetime import timedelta
from decimal import Decimal as D
import unittest
import test_smile as fixture
import test_options as option_fixture
from test_short_options import policy
from test_delta_hedging import hedge_policy
from algoLibs.market_data.duckdb import DuckDBDatabase

T=fixture.T

def package_policy():
    return dict(model_id='sequential_option_package_v1',ordering='long_sales_short_covers_buys_short_sales_then_symbol',execution_schedule='one_leg_per_available_event',failure_policy='cancel_remaining_unwind_actual',reentry_after_failure='halt_new_packages_for_run',unwind_delay_seconds=1,unwind_cancel_after_seconds=4,capital_model='standalone_additive_v1',hedge_model='actual_positions_existing_policy',max_active_packages=1,applicability='research_assumption')

class PackageSmileTests(unittest.TestCase):
    run_smile=fixture.SmileTests.run_smile
    run_options=option_fixture.OptionTests.run_options
    read=fixture.SmileTests.read
    def setUp(self):
        fixture.SmileTests.setUp(self)
        self.spec.update(initial_cash='20000',end=(T+timedelta(seconds=10)).isoformat(),capital_policy=policy(),hedge_policy=hedge_policy(),package_policy=package_policy())
        self.spec['hedge_policy']['financing'].update(short_model='research_cash_secured_borrow_v1',borrow_limit_units='1000')
        self.recipe.update(schema='iv-smile-relative-value-v1',name='Synthetic rich cheap hedged package',candidate_symbols=['CALL','RICH'],max_positions=2,cancel_after_seconds=6)
        self.spec['contracts'].append(dict(self.spec['contracts'][0],symbol='RICH',instrument_id=6,strike='105'))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("INSERT INTO public.instrument SELECT * REPLACE (6 AS instrument_id,105 AS strike) FROM public.instrument WHERE instrument_id=1")
            c.execute("INSERT INTO public.venue_instrument SELECT * REPLACE (6 AS instrument_id,'RICH' AS venue_symbol) FROM public.venue_instrument WHERE instrument_id=1")
            c.execute('UPDATE public.instrument SET contract_size=1,lot_size=1,tick_size=.01 WHERE instrument_id=2')
            c.execute('UPDATE public.venue_instrument SET contract_size=1,lot_size=1,tick_size=.01 WHERE instrument_id=2')
            for i in range(6,11):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(seconds=i),T+timedelta(seconds=i),i,T+timedelta(seconds=5)])
            c.execute('UPDATE live.quote SET bid_px=3.98,ask_px=4.00,mark_px=3.99 WHERE instrument_id=1 AND ts<?',[T+timedelta(seconds=5)])
            c.execute('UPDATE live.quote SET bid_px=7.95,ask_px=7.97,mark_px=7.96 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=5)])
            c.execute('UPDATE live.quote SET bid_qty=1000,ask_qty=1000 WHERE instrument_id=2')
            c.execute('INSERT INTO live.quote SELECT * REPLACE (6 AS instrument_id,9.87 AS bid_px,9.89 AS ask_px,9.88 AS mark_px) FROM live.quote WHERE instrument_id=1')
            c.execute('UPDATE live.quote SET bid_px=5.89,ask_px=5.91,mark_px=5.90 WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=5)])
        db.close()

    def test_rich_cheap_package_and_delayed_hedge_use_actual_same_account_fills(self):
        out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('20785'),D('785'),D('6')))
        self.assertEqual([(f['symbol'],f['side'],f['quantity'],f['time']) for f in r['fills']],[('CALL','buy',D(1),T+timedelta(seconds=2)),('RICH','sell',D(1),T+timedelta(seconds=3)),('UNDERLYING','sell',D(2),T+timedelta(seconds=4)),('CALL','sell',D(1),T+timedelta(seconds=6)),('RICH','buy',D(1),T+timedelta(seconds=7)),('UNDERLYING','buy',D(2),T+timedelta(seconds=8))])
        self.assertTrue(all(q==0 for s,q in r['final_quantities']))
        self.assertEqual(self.read(out,'research.json')['run_details']['reconciliation']['status'],'passed')

    def test_failed_second_leg_retains_first_fill_and_hedge_until_delayed_unwind(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_qty=0 WHERE instrument_id=6 AND ts=?',[T+timedelta(seconds=3)])
        db.close();r=self.read(self.run_smile(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19994'),D('-6'),D('4')))
        self.assertEqual([(f['symbol'],f['side'],f['time']) for f in r['fills']],[('CALL','buy',T+timedelta(seconds=2)),('UNDERLYING','sell',T+timedelta(seconds=3)),('CALL','sell',T+timedelta(seconds=4)),('UNDERLYING','buy',T+timedelta(seconds=5))])
        self.assertTrue(any(o['symbol']=='RICH' and o['reason']=='insufficient_size' for o in r['orders']))
        self.assertTrue(all(q==0 for s,q in r['final_quantities']))

    def test_missing_second_leg_times_out_before_unwinding_real_partial_exposure(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM live.quote WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=3.98,ask_px=4,mark_px=3.99 WHERE instrument_id=1')
        db.close();r=self.read(self.run_smile(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19994'),D('-6'),D('4')))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('UNDERLYING',T+timedelta(seconds=3)),('CALL',T+timedelta(seconds=8)),('UNDERLYING',T+timedelta(seconds=9))])
        self.assertTrue(any(o['symbol']=='RICH' and o['reason']=='cancelled_expired' and o['time']==T+timedelta(seconds=7) for o in r['orders']))

    def test_failed_unwind_keeps_actual_option_hedge_and_incomplete_obligation(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_qty=0 WHERE instrument_id=6 AND ts=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=3.98,ask_px=4,mark_px=3.99 WHERE instrument_id=1')
            c.execute('UPDATE live.quote SET bid_qty=0 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=4)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['total_fees'],r['equity'][-1]['equity']),('incomplete',D('24698'),D(2),D('19997')))
        self.assertEqual({s:q for s,q in r['final_quantities'] if q},dict(CALL=D(1),UNDERLYING=D(-51)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('UNDERLYING',T+timedelta(seconds=3))])
        obligation=next(o for o in r['obligations'] if o['kind']=='package_unwind')
        self.assertEqual((obligation['included_in_positions'],obligation['positions']), (True,[dict(symbol='CALL',quantity=D(1))]))
        self.assertTrue(sum(o['symbol']=='CALL' and o['reason']=='insufficient_size' for o in r['orders'])>=2)
        self.assertEqual(self.read(out,'report.json')['status'],'incomplete')

    def test_sequential_capital_checks_include_actual_first_leg_and_hedge_costs_without_offsets(self):
        self.spec['initial_cash']='2000'
        r=self.read(self.run_smile(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('1996'),D('-4'),D(2)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('CALL',T+timedelta(seconds=4))])
        for symbol in ('RICH','UNDERLYING'):self.assertTrue(any(o['symbol']==symbol and o['reason']=='insufficient_opening_capital' for o in r['orders']))
        partial=next(e for e in r['equity'] if e['time']==T+timedelta(seconds=2))
        self.assertEqual((partial['cash'],partial['holdings_value'],partial['equity']),(D('1599'),D('399'),D('1998')))

    def test_inconsistent_group_eligibility_is_rejected_before_any_leg_posts(self):
        self.targets=[dict(id='group-cheap',symbol='CALL',time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(1),expires_at=option_fixture.stamp(5),contracts='1',group_id='group',package_id='group',leg_id='cheap',group_action='entry'),dict(id='group-rich',symbol='RICH',time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(2),expires_at=option_fixture.stamp(5),contracts='-1',group_id='group',package_id='group',leg_id='rich',group_action='entry')]
        with self.assertRaisesRegex(ValueError,'[Gg]roup'):self.run_options()
        self.assertFalse((self.root/'run/result.json').exists())

    def test_group_deadline_runs_without_a_quote_packet_at_the_deadline(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM live.quote WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('DELETE FROM live.quote WHERE ts=?',[T+timedelta(seconds=7)])
            c.execute('UPDATE live.quote SET bid_px=3.98,ask_px=4,mark_px=3.99 WHERE instrument_id=1')
        db.close();r=self.read(self.run_smile(),'result.json')
        self.assertEqual((r['final_cash'],r['total_fees']),(D('19994'),D(4)))
        self.assertTrue(any(o['symbol']=='RICH' and o['reason']=='cancelled_expired' and o['time']==T+timedelta(seconds=7) for o in r['orders']))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills'] if f['side'] in ('sell','buy')][-2:],[('CALL',T+timedelta(seconds=8)),('UNDERLYING',T+timedelta(seconds=9))])

    def test_package_entry_requires_a_complete_signed_pair(self):
        self.targets=[dict(id='group-cheap',symbol='CALL',time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(1),expires_at=option_fixture.stamp(5),contracts='1',group_id='group',package_id='group',leg_id='cheap',group_action='entry')]
        with self.assertRaisesRegex(ValueError,'[Gg]roup|[Pp]ackage'):self.run_options()
        self.assertFalse((self.root/'run/result.json').exists())

    def test_exit_cannot_reference_an_unknown_package_entry(self):
        self.targets=[dict(id='exit-cheap',symbol='CALL',time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(1),expires_at=option_fixture.stamp(5),contracts='0',group_id='exit',package_id='unknown',leg_id='cheap',group_action='exit',related_group_id='unknown')]
        with self.assertRaisesRegex(ValueError,'[Gg]roup|[Pp]ackage'):self.run_options()

    def test_new_package_cannot_supersede_a_partially_filled_package(self):
        self.targets=[]
        for group,decision,execute,cancel in [('a',0,1,5),('b',2,3,7)]:
            for symbol,leg,quantity in [('CALL','cheap','1'),('RICH','rich','-1')]:self.targets.append(dict(id=group+'-'+leg,symbol=symbol,time=option_fixture.stamp(decision),earliest_execution=option_fixture.stamp(execute),expires_at=option_fixture.stamp(cancel),contracts=quantity,group_id=group,package_id=group,leg_id=leg,group_action='entry'))
        r=self.read(self.run_options(),'result.json')
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills'] if f['symbol'] in ('CALL','RICH')],[('CALL',T+timedelta(seconds=1)),('RICH',T+timedelta(seconds=2))])
        self.assertTrue(all(o['filled_quantity']==0 for o in r['orders'] if o['id'].startswith('b-')))
        self.assertEqual({o['reason'] for o in r['orders'] if o['id'].startswith('b-')},{'package_overlap'})
        state=next(s for s in r['capital_history'] if s['time']==T+timedelta(seconds=2))
        self.assertEqual((state['cash'],{p['symbol']:p['quantity'] for p in state['positions']}),(D('20585'),dict(CALL=D(1),RICH=D(-1))))

    def test_package_holding_limit_uses_first_actual_leg_fill_time(self):
        self.spec['end']=option_fixture.stamp(6);self.recipe['max_hold_seconds']=1
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=3.98,ask_px=4,mark_px=3.99 WHERE instrument_id=1')
            c.execute('UPDATE live.quote SET bid_px=9.87,ask_px=9.89,mark_px=9.88 WHERE instrument_id=6')
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19992'),D('-8'),D(4)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('RICH',T+timedelta(seconds=3)),('CALL',T+timedelta(seconds=4)),('RICH',T+timedelta(seconds=5))])
        self.assertTrue(any(d['reason']=='package_time_exit' and d['time']==T+timedelta(seconds=3) for d in self.read(out,'smile.json')['decisions']))

    def test_holding_limit_cancels_missing_entry_leg_and_closes_actual_partial_package(self):
        self.spec['end']=option_fixture.stamp(6);self.recipe['max_hold_seconds']=1
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM live.quote WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=3.98,ask_px=4,mark_px=3.99 WHERE instrument_id=1')
        db.close();r=self.read(self.run_smile(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19994'),D('-6'),D(4)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('UNDERLYING',T+timedelta(seconds=3)),('CALL',T+timedelta(seconds=4)),('UNDERLYING',T+timedelta(seconds=5))])
        self.assertTrue(any(o['symbol']=='RICH' and o['reason']=='package_cancelled_for_close' and o['time']==T+timedelta(seconds=3) for o in r['orders']))

    def test_loss_limit_closes_both_signed_legs_using_real_cost_basis(self):
        self.spec['end']=option_fixture.stamp(6)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=1.98,ask_px=2,mark_px=1.99 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=3)])
            c.execute('UPDATE live.quote SET bid_px=9.87,ask_px=9.89,mark_px=9.88 WHERE instrument_id=6')
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19792'),D('-208'),D(4)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('RICH',T+timedelta(seconds=3)),('CALL',T+timedelta(seconds=4)),('RICH',T+timedelta(seconds=5))])
        self.assertTrue(any(d['reason']=='package_stop_exit' for d in self.read(out,'smile.json')['decisions']))

    def prepare_roll(self):
        self.recipe['roll_before_expiry_seconds']=365*86400-4
        expiry=T+timedelta(days=730)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for ident,symbol,strike,template in [(7,'NEXTCHEAP',100,1),(8,'NEXTRICH',105,6),(9,'NEXT80',80,3),(10,'NEXT110',110,4),(11,'NEXT120',120,5)]:
                original=next(x for x in self.spec['contracts'] if x['instrument_id']==template)
                self.spec['contracts'].append(dict(original,symbol=symbol,instrument_id=ident,expiry=expiry.isoformat(),settlement_time=expiry.isoformat()))
                c.execute('INSERT INTO public.instrument SELECT * REPLACE (? AS instrument_id,? AS expiry_ts) FROM public.instrument WHERE instrument_id=?',[ident,expiry,template])
                c.execute('INSERT INTO public.venue_instrument SELECT * REPLACE (? AS instrument_id,? AS venue_symbol) FROM public.venue_instrument WHERE instrument_id=?',[ident,symbol,template])
                for i in range(11):
                    price=D('4') if ident==7 else D('14') if ident==8 else fixture.option_price(strike,.2,i,days=730)
                    c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,?,1,?,1,?,?,?,?,?,?)',[T+timedelta(seconds=i),ident,T+timedelta(seconds=i),i,price-D('.01'),price+D('.01'),1000,1000,price])
        db.close();self.recipe['candidate_symbols']+=['NEXTCHEAP','NEXTRICH'];self.recipe['reference_symbols']+=['NEXT80','NEXT110','NEXT120']

    def test_roll_closes_old_actual_legs_before_entering_a_later_expiry_package(self):
        self.prepare_roll();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills'] if f['symbol']!='UNDERLYING'],[('CALL',T+timedelta(seconds=2)),('RICH',T+timedelta(seconds=3)),('CALL',T+timedelta(seconds=5)),('RICH',T+timedelta(seconds=6)),('NEXTCHEAP',T+timedelta(seconds=7)),('NEXTRICH',T+timedelta(seconds=8))])
        targets=self.read(out,'generated-targets.json');old=next(t for t in targets if t.get('group_action')=='roll_exit');new=next(t for t in targets if t.get('group_action')=='roll_entry')
        self.assertEqual(new['related_group_id'],old['group_id']);self.assertNotEqual(new['package_id'],old['package_id'])
        self.assertEqual({s:q for s,q in r['final_quantities'] if s in ('CALL','RICH','NEXTCHEAP','NEXTRICH')},dict(CALL=D(0),RICH=D(0),NEXTCHEAP=D(1),NEXTRICH=D(-1)))

    def test_failed_roll_cover_retains_old_short_and_never_enters_replacement(self):
        self.prepare_roll();db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET ask_qty=0 WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=6)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual(r['status'],'incomplete')
        self.assertEqual({s:q for s,q in r['final_quantities'] if s in ('CALL','RICH','NEXTCHEAP','NEXTRICH')},dict(CALL=D(0),RICH=D(-1),NEXTCHEAP=D(0),NEXTRICH=D(0)))
        self.assertFalse(any(f['symbol'] in ('NEXTCHEAP','NEXTRICH') for f in r['fills']))
        self.assertEqual(next(o for o in r['obligations'] if o['kind']=='package_unwind')['positions'],[dict(symbol='RICH',quantity=D(-1))])
        self.assertTrue(any(f['symbol']=='UNDERLYING' and f['quantity_after']>0 for f in r['fills']))
        self.assertTrue(any(o['symbol']=='RICH' and o['reason']=='insufficient_size' and o['time']==T+timedelta(seconds=6) for o in r['orders']))

    def test_delayed_hedge_intent_never_substitutes_for_actual_underlying_exposure(self):
        self.spec['hedge_policy']['execution_delay_seconds']=3
        r=self.read(self.run_smile(),'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('20787'),D('787'),D(4)))
        self.assertEqual([f['symbol'] for f in r['fills']],['CALL','RICH','CALL','RICH'])
        unhedged=next(h for h in r['hedge_history'] if h['time']==T+timedelta(seconds=4))
        self.assertEqual(unhedged['actual_quantity'],D(0));self.assertGreater(abs(unhedged['net_delta']),D(1))
        self.assertTrue(any(o['symbol']=='UNDERLYING' and o['reason']=='hedge_exposure_changed' for o in r['orders']))

    def test_package_evidence_reconciles_legs_underlying_costs_and_actual_partial_states(self):
        import pandas as pd
        out=self.run_smile();section=self.read(out,'research.json')['sections'].get('packages')
        self.assertIsNotNone(section,'Canonical package evidence is required')
        self.assertEqual(self.read(out,'packages.json'),section)
        summary=section['summary']
        self.assertEqual((summary['option_package_pnl'],summary['underlying_pnl'],summary['financing_pnl'],summary['account_net_pnl'],summary['net_pnl_residual']),(D(787),D(-2),D(0),D(785),D(0)))
        self.assertEqual((summary['option_fees'],summary['hedge_fees'],summary['total_fees']),(D(4),D(2),D(6)))
        self.assertEqual({x['symbol']:x['net_pnl'] for x in section['legs']},dict(CALL=D(393),RICH=D(394)))
        self.assertEqual([(p['status'],p['net_pnl']) for p in section['packages']],[('closed',D(787))])
        self.assertTrue(any(e['time']==T+timedelta(seconds=2) and e['status']=='partial' and e['group_action']=='entry' and e['positions']==[dict(symbol='CALL',quantity=D(1))] for e in section['events']))
        self.assertEqual({f['leg_id'] for f in section['fills']},{'cheap','rich'})
        self.assertEqual(len(section['fills']),4);self.assertTrue(all(f['group_id'] and f['package_id'] for f in section['fills']))
        self.assertTrue(section['fit_points']);self.assertTrue(section['exposures']);self.assertTrue(section['approximate_attribution'])
        book=pd.ExcelFile(out/'report.xlsx');self.assertTrue({'Package Summary','Package Legs','Package Events','Package Orders','Package Fills','Package Policy'}<=set(book.sheet_names))

    def test_old_package_exit_cannot_close_or_cancel_a_new_owner_of_the_same_contracts(self):
        for close_action in ('exit','unwind'):
            with self.subTest(action=close_action):
                self.targets=[]
                for group,package,action,parent,decision,execute,cancel in [('a','a','entry',None,0,1,4),('a-close','a','exit','a',3,4,7),('b','b','entry',None,6,7,10),('stale-a','a',close_action,'a',8,9,10)]:
                    for symbol,leg,quantity in [('CALL','cheap','1'),('RICH','rich','-1')]:self.targets.append(dict(id=group+'-'+leg,symbol=symbol,time=option_fixture.stamp(decision),earliest_execution=option_fixture.stamp(execute),expires_at=option_fixture.stamp(cancel),contracts=quantity if action=='entry' else '0',group_id=group,package_id=package,leg_id=leg,group_action=action,related_group_id=parent))
                out=self.run_options('owner-'+close_action);r=self.read(out,'result.json')
                self.assertEqual({s:q for s,q in r['final_quantities'] if s in ('CALL','RICH')},dict(CALL=D(1),RICH=D(-1)))
                self.assertEqual({o['reason'] for o in r['orders'] if o['id'].startswith('stale-a')},{'package_not_owner'})
                self.assertTrue(any(f['symbol']=='RICH' and f['time']==T+timedelta(seconds=8) for f in r['fills']))
                packages=self.read(out,'packages.json')['packages'];self.assertEqual({p['package_id']:p['status'] for p in packages},dict(a='closed',b='open'))

    def test_saved_package_profiles_freeze_complete_settings_and_file_database_replay_agree(self):
        import json
        from uuid import uuid4
        from test_backtest_definitions import DefinitionTests
        from test_execution_profiles import cost_profile
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate');references={};published={}
        configurations={
            'account':('research_package_option_account_v1',dict(initial_cash='20000',cash_quantum='.01',initial_holdings={},desired_initial_allocations={},capital_policy=self.spec['capital_policy'],hedge_policy=self.spec['hedge_policy'],package_policy=self.spec['package_policy'])),
            'allocation':('smile_pair_fixed_contracts_v1',dict(contracts='1',max_positions=2))}
        for kind,(model,parameters) in configurations.items():
            profile=cost_profile();profile.update(model_id=model);profile['scope'].update(product='option',quote_currency='USD');profile['periods'][0]['parameters']=parameters
            key='package-'+kind+'-'+uuid4().hex;path=self.root/(kind+'.json');path.write_text(json.dumps(profile))
            published[kind]=command('profiles','publish','--key',key,'--version',1,'--kind',kind,'--name',kind,'--config',path)
            references[kind]=dict(key=key,version=1)
        refs=self.root/'refs.json';refs.write_text(json.dumps(references));key='package-definition-'+uuid4().hex
        saved=command('definitions','publish','--key',key,'--version',1,'--name','Hedged relative value','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json','--profiles',refs)
        definition=self.root/'definition.json';definition.write_text(json.dumps(saved))
        for name,flags in [('database',['--definition',key,'--definition-version',1]),('file',['--definition-file',definition])]:
            preview=self.root/(name+'-preview');out=self.root/name
            command('options',*flags,'--dry-run','--output',preview)
            frozen=json.loads((preview/'resolved-definition.json').read_text());self.assertEqual(frozen['configuration']['profiles'],published)
            command('options',*flags,'--resolved-definition',preview/'resolved-definition.json','--output',out)
            for artifact in ('result.json','smile.json','hedge.json','packages.json','report.json'):self.assertEqual(self.read(out,artifact),self.read(original,artifact),artifact)
        from copy import deepcopy
        changed=deepcopy(self.spec['package_policy']);changed['unwind_delay_seconds']=2
        overrides=self.root/'override.json';overrides.write_text(json.dumps(dict(spec=dict(package_policy=changed))))
        with self.assertRaisesRegex(ValueError,'conflict'):command('options','--definition',key,'--definition-version',1,'--overrides',overrides,'--dry-run','--output',self.root/'override-preview')
        self.dbpath.unlink()
        from unittest.mock import patch
        import os,contextlib,io
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):fixture.main(['options','--replay',str(self.root/'database'),'--output',str(self.root/'offline')])
        for artifact in ('result.json','packages.json','hedge.json','report.json','research.json'):self.assertEqual(self.read(self.root/'offline',artifact),self.read(self.root/'database',artifact),artifact)

    def validation_plan(self,mode='holdout',test_bars=9):
        import hashlib
        return dict(schema='chronological-validation-v2',name='Hedged packages '+mode,hypothesis='Predeclared rich cheap relative value',capital_policy='independent_reset_accounts',selection_rule='frozen_recipe',recipe_sha256=hashlib.sha256((self.root/'recipe.json').read_bytes()).hexdigest(),inspected_through=None,prior_trials=dict(status='unknown'),statistics=dict(seed=23,block_days=2,replications=200,confidence=.95,iid_assumption=False,benchmark_annual_sharpe='0'),mode=mode,bounds=dict(start=option_fixture.stamp(0),end=option_fixture.stamp(10)),designation='development',window=dict(train_bars=1,test_bars=test_bars,step_bars=test_bars,gap_bars=0,partial_final_fold='drop'),feature_history_policy='restart_from_declared_warmup',max_evaluations=8)

    def test_combined_holdout_walk_forward_and_portable_replay_reuse_ordinary_accounts(self):
        import os,json,contextlib,io
        from unittest.mock import patch
        original=self.run_smile('original')
        for mode,length,count in [('holdout',9,1),('rolling',3,3)]:
            path=self.root/'plan.json';path.write_text(json.dumps(self.validation_plan(mode,length)));preview=self.root/(mode+'-preview');out=self.root/mode
            flags=['validate','--snapshot',str(original/'market-data'),'--spec',str(self.root/'spec.json'),'--recipe',str(self.root/'recipe.json'),'--plan',str(path),'--portable']
            with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
                fixture.main([*flags,'--dry-run','--output',str(preview)])
                fixture.main([*flags,'--resolved-plan',str(preview/'resolved-plan.json'),'--output',str(out)])
                self.assertEqual([f['status'] for f in self.read(out,'validation.json')['folds']],['succeeded']*count)
                if mode=='holdout':
                    child=out/'cases/fold-001/run';self.assertEqual(self.read(child,'result.json')['final_cash'],D('20785'))
                    self.assertEqual(self.read(child,'packages.json')['summary']['account_net_pnl'],D('785'))
                fixture.main(['validate','--replay',str(out),'--output',str(self.root/(mode+'-replay'))])
            self.assertEqual(self.read(self.root/(mode+'-replay'),'replay-verification.json')['status'],'verified')
        frozen=self.root/'holdout/common/recipe.json';frozen.write_bytes(frozen.read_bytes()+b'\n')
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()),self.assertRaises(ValueError):fixture.main(['validate','--replay',str(self.root/'holdout'),'--output',str(self.root/'changed-study')])

    def test_saved_package_study_template_retains_frozen_group_models_and_portable_children(self):
        import json,os,contextlib,io
        from uuid import uuid4
        from unittest.mock import patch
        from test_backtest_definitions import DefinitionTests
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate');key='package-template-def-'+uuid4().hex
        command('definitions','publish','--key',key,'--version',1,'--name','Saved package','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json')
        plan=self.root/'plan.json';plan.write_text(json.dumps(self.validation_plan()));template='package-study-'+uuid4().hex
        command('templates','publish','--key',template,'--version',1,'--name','Saved package study','--definition',key,'--definition-version',1,'--plan',plan,'--portable')
        preview=self.root/'template-preview';out=self.root/'template-study'
        command('validate','--template',template,'--template-version',1,'--dry-run','--output',preview)
        command('validate','--template',template,'--template-version',1,'--resolved-plan',preview/'resolved-plan.json','--output',out)
        self.assertEqual(self.read(out/'cases/fold-001/run','result.json')['final_cash'],D('20785'))
        self.assertEqual(self.read(out,'validation.json')['study_template']['key'],template)
        self.assertEqual(self.read(out/'cases/fold-001/run','result.json')['spec']['package_policy'],self.spec['package_policy'])
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):fixture.main(['validate','--replay',str(out),'--output',str(self.root/'template-offline')])
        self.assertEqual(self.read(self.root/'template-offline','replay-verification.json')['status'],'verified')

    def test_package_threshold_selection_uses_training_only_and_future_test_changes_cannot_select_it(self):
        import json,os,contextlib,io
        from unittest.mock import patch
        self.spec.update(end=(T+timedelta(hours=48)).isoformat(),interval_seconds=3600,max_quote_age_seconds=3600)
        self.spec['hedge_policy'].update(max_observation_age_seconds=3600,max_frame_skew_seconds=0,execution_delay_seconds=3600,cancel_after_seconds=14400)
        self.recipe.update(max_hold_seconds=86400,execution_delay_seconds=3600,cancel_after_seconds=21600,max_quote_age_seconds=3600,max_frame_skew_seconds=0)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(1,11):c.execute('UPDATE live.quote SET ts=?,recv_ts=? WHERE ts=?',[T+timedelta(hours=i),T+timedelta(hours=i),T+timedelta(seconds=i)])
            for i in range(11,49):c.execute('INSERT INTO live.quote SELECT * REPLACE (? AS ts,? AS recv_ts,? AS feed_seq) FROM live.quote WHERE ts=?',[T+timedelta(hours=i),T+timedelta(hours=i),i,T+timedelta(hours=10)])
            for i in range(49):
                for ident,strike in [(1,100),(6,105),(3,80),(4,110),(5,120)]:
                    price=D('3.99') if ident==1 and i<5 else D('9.88') if ident==6 and i<5 else fixture.option_price(strike,.2,i*3600).quantize(D('.01'))
                    c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=? AND ts=?',[price-D('.01'),price+D('.01'),price,ident,T+timedelta(hours=i)])
        db.close();original=self.run_smile('training-source')
        plan=self.validation_plan();plan.update(selection_rule='training_rank',bounds=dict(start=T.isoformat(),end=(T+timedelta(hours=48)).isoformat()),window=dict(train_bars=24,test_bars=24,step_bars=24,gap_bars=0,partial_final_fold='drop'),max_evaluations=4,selection=dict(rule='training_rank',objective='net_return',minimum_complete_training_days=1,tie_break='resolved_recipe_sha256_ascending',candidate_failure_policy='fail_fold',candidates=[dict(id='active',recipe_overrides=dict(entry_residual='.04')),dict(id='inactive',recipe_overrides=dict(entry_residual='.30'))]))
        path=self.root/'training-plan.json';path.write_text(json.dumps(plan))
        def run(source,name):
            out=self.root/name;preview=self.root/(name+'-preview');flags=['validate','--snapshot',str(source/'market-data'),'--spec',str(self.root/'spec.json'),'--recipe',str(self.root/'recipe.json'),'--plan',str(path),'--portable']
            with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
                fixture.main([*flags,'--dry-run','--output',str(preview)])
                fixture.main([*flags,'--resolved-plan',str(preview/'resolved-plan.json'),'--output',str(out)])
            return out
        first=run(original,'ranked');report=self.read(first,'validation.json');self.assertEqual(report['folds'][0]['status'],'succeeded',msg=str(report['folds']));selection=report['selections']['fold-001']
        self.assertEqual((selection['selected_candidate'],selection['training_data_cutoff'],selection['simulated_selection_cutoff']),('active',T+timedelta(hours=24),T+timedelta(hours=24)))
        self.assertGreater(next(t['score'] for t in selection['trials'] if t['case_id']=='active'),D(0))
        self.assertEqual(next(t['score'] for t in selection['trials'] if t['case_id']=='inactive'),D(0))
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):fixture.main(['validate','--replay',str(first),'--output',str(self.root/'ranked-replay')])
        self.assertEqual(self.read(self.root/'ranked-replay','replay-verification.json')['status'],'verified')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for ident,price in [(1,D('3.99')),(6,D('9.88'))]:c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=? AND ts>=? AND ts<?',[price-D('.01'),price+D('.01'),price,ident,T+timedelta(hours=25),T+timedelta(hours=30)])
        db.close();changed=self.run_smile('changed-source');second=run(changed,'changed-ranked');again=self.read(second,'validation.json')['selections']['fold-001']
        self.assertEqual(again['selected_candidate'],selection['selected_candidate'])
        self.assertEqual([(t['case_id'],t['score'],t['eligible']) for t in again['trials']],[(t['case_id'],t['score'],t['eligible']) for t in selection['trials']])
        self.assertNotEqual(self.read(first/'cases/fold-001/run','result.json')['final_cash'],self.read(second/'cases/fold-001/run','result.json')['final_cash'])

    def test_interrupted_registry_indexing_reconciles_package_evidence_twice_without_changing_accounts(self):
        import json,hashlib
        from unittest.mock import patch
        from test_backtest_definitions import DefinitionTests
        command=lambda *args:DefinitionTests.command(self,*args)
        command('definitions','migrate');(self.root/'spec.json').write_text(json.dumps(self.spec));(self.root/'recipe.json').write_text(json.dumps(self.recipe));out=self.root/'interrupted'
        # External relational connection boundary only; native market reads and
        # all strategy/execution/accounting/report components are real.
        with patch('sqlalchemy.engine.Engine.connect',side_effect=ConnectionError('synthetic registry connection interrupted')):
            command('options','--duckdb',self.dbpath,'--spec',self.root/'spec.json','--recipe',self.root/'recipe.json','--output',out)
        receipts=[p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json'))]
        self.assertEqual(len(receipts),1);receipt=receipts[0];run=json.loads(receipt.read_text())['record']['run_id']
        before={p.relative_to(out).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in out.rglob('*') if p.is_file()};self.dbpath.unlink()
        command('runs','reconcile','--receipt',receipt);command('runs','reconcile','--receipt',receipt)
        record=command('runs','show','--id',run)
        self.assertEqual((record['execution_status'],record['publication_status']),('succeeded','published'))
        from algoLibs.market_data.types import decode
        summary=decode(record['summary']);self.assertEqual((summary.get('package_count'),summary.get('option_package_pnl')),(1,D('787')))
        self.assertEqual(record['summary'],json.loads((out/'report.json').read_text()))
        self.assertEqual(record['snapshot']['resolved']['spec']['package_policy'],self.spec['package_policy'])
        self.assertEqual(before,{p.relative_to(out).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in out.rglob('*') if p.is_file()})

    def test_package_workflow_rejects_ungrouped_option_targets_before_account_execution(self):
        with self.assertRaises(ValueError):self.run_options()
        self.assertEqual(list(self.root.glob('.option-run-*/result.json')),[])

    def test_saved_relative_value_recipe_rejects_candidates_without_declared_short_admission(self):
        import json
        from uuid import uuid4
        from test_backtest_definitions import DefinitionTests
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate')
        self.spec['capital_policy']['admitted_short_rights']=['put'];(self.root/'spec.json').write_text(json.dumps(self.spec))
        with self.assertRaisesRegex(ValueError,'[Cc]andidate|[Aa]dmission'):
            command('definitions','publish','--key','unsupported-candidates-'+uuid4().hex,'--version',1,'--name','Unsupported short candidates','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json')

    def test_unsupported_package_execution_offsets_and_incomplete_models_fail_before_accounts(self):
        from copy import deepcopy
        original=deepcopy(self.spec)
        cases=[('atomic',dict(model_id='atomic_research_fill_v1')),('offsets',dict(capital_model='vertical_spread_offsets_v1')),('schedule',dict(execution_schedule='simultaneous')),('reentry',dict(reentry_after_failure='ignore_failed_legs')),('delay',dict(unwind_delay_seconds=0)),('partial-model',dict(unwind_cancel_after_seconds=None)),('boolean-count',dict(max_active_packages=True))]
        for name,change in cases:
            with self.subTest(name=name):
                self.spec=deepcopy(original);self.spec['package_policy'].update(change)
                with self.assertRaises((ValueError,TypeError)):self.run_smile(name)
        for name,key in [('no-option-capital','capital_policy'),('no-hedge-policy','hedge_policy'),('no-group-policy','package_policy')]:
            with self.subTest(name=name):
                self.spec=deepcopy(original);self.spec[key]=None
                with self.assertRaises(ValueError):self.run_smile(name)
        self.assertEqual(list(self.root.glob('.option-run-*/result.json')),[])

    def test_combined_carry_insolvency_retains_failed_covers_debt_and_native_replay(self):
        self.spec.update(initial_cash='6300',end=(T+timedelta(days=10)).isoformat(),interval_seconds=86400,max_quote_age_seconds=86400)
        self.spec['hedge_policy'].update(max_observation_age_seconds=86400,max_frame_skew_seconds=0,execution_delay_seconds=86400,cancel_after_seconds=345600)
        self.spec['hedge_policy']['financing']['borrow_rate_annual']='36500'
        self.recipe.update(max_hold_seconds=365*86400,execution_delay_seconds=86400,cancel_after_seconds=6*86400,max_quote_age_seconds=86400,max_frame_skew_seconds=0)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(1,11):c.execute('UPDATE live.quote SET ts=?,recv_ts=? WHERE ts=?',[T+timedelta(days=i),T+timedelta(days=i),T+timedelta(seconds=i)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['realised_pnl'],r['total_fees'],r['equity'][-1]['equity']),('insolvent',D('-112122'),D('-119607'),D(4),D('-112912')))
        self.assertEqual({s:q for s,q in r['final_quantities'] if q},dict(RICH=D(-1),UNDERLYING=D(-2)))
        self.assertEqual(sum((e['borrow_cost'] for e in r['financing']),D(0)),D('120000'))
        self.assertEqual(next(o for o in r['obligations'] if o['kind']=='cash_debt')['amount'],D('112122'))
        self.assertTrue(all(any(o['symbol']==symbol and o['reason']=='insufficient_cash' for o in r['orders']) for symbol in ('RICH','UNDERLYING')))
        self.assertTrue(any(f['symbol']=='CALL' and f['side']=='sell' and f['time']==T+timedelta(days=6) for f in r['fills']))
        self.assertEqual(self.read(out,'packages.json')['summary']['net_pnl_residual'],D(0))
        self.dbpath.unlink();replayed=self.run_options('insolvent-replay',replay=out)
        for artifact in ('result.json','packages.json','hedge.json','report.json','research.json'):self.assertEqual(self.read(replayed,artifact),self.read(out,artifact),artifact)

    def test_mixed_cash_settlements_close_each_leg_once_and_keep_unliquidated_hedge(self):
        expiry=T+timedelta(days=365);self.spec['end']=(expiry+timedelta(seconds=2)).isoformat()
        self.targets=[]
        for symbol,leg,quantity in [('CALL','cheap','1'),('RICH','rich','-1')]:self.targets.append(dict(id='settle-'+leg,symbol=symbol,time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(1),expires_at=option_fixture.stamp(5),contracts=quantity,group_id='settle',package_id='settle',leg_id=leg,group_action='entry'))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM public.md_delivery_price')
            for ident in (1,6):c.execute('INSERT INTO public.md_delivery_price (ts,instrument_id,venue_id,delivery_price) VALUES (?,?,1,103)',[expiry+timedelta(seconds=1),ident])
        db.close();out=self.run_options();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['realised_pnl'],r['total_fees'],r['equity'][-1]['equity']),('incomplete',D('21783'),D('885'),D(4),D('20883')))
        self.assertEqual({s:q for s,q in r['final_quantities'] if q},dict(UNDERLYING=D(-9)))
        self.assertEqual([(e['symbol'],e['payoff']) for e in r['lifecycle']],[('CALL',D(300)),('RICH',D(0))])
        self.assertTrue(any(o['kind']=='liquidation' and o['symbol']=='UNDERLYING' for o in r['obligations']))
        summary=self.read(out,'packages.json')['summary'];self.assertEqual((summary['option_package_pnl'],summary['underlying_pnl'],summary['last_known_underlying_pnl'],summary['account_net_pnl'],summary['last_known_account_net_pnl'],summary['net_pnl_residual']),(D(885),None,D(-2),None,D(883),D(0)))
        self.assertEqual(self.read(out,'packages.json')['packages'][0]['status'],'closed')

    def test_future_chain_and_underlying_changes_cannot_rewrite_prior_package_fills_or_greeks(self):
        first=self.run_smile('first');before=self.read(first,'result.json');fit=self.read(first,'smile.json')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for ident,bid,ask,mark in [(1,'20.95','21.05','21'),(6,'16','16.02','16.01'),(2,'120','120','120')]:c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=? AND ts>=?',[bid,ask,mark,ident,T+timedelta(seconds=5)])
        db.close();second=self.run_smile('future');after=self.read(second,'result.json');changedfit=self.read(second,'smile.json');cutoff=T+timedelta(seconds=4)
        for key in ('fills','hedge_history','package_history','financing'):
            self.assertEqual([r for r in before[key] if r['time']<=cutoff],[r for r in after[key] if r['time']<=cutoff],key)
        for key in ('points','decisions','exposures','attribution'):self.assertEqual([r for r in fit[key] if r['time']<=cutoff],[r for r in changedfit[key] if r['time']<=cutoff],key)
        self.assertNotEqual(before['final_cash'],after['final_cash'])

    def test_capital_cancelled_partial_group_halts_later_package_entries(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM live.quote WHERE instrument_id=1 AND ts>=? AND ts<?',[T+timedelta(seconds=3),T+timedelta(seconds=6)])
            c.execute('DELETE FROM live.quote WHERE instrument_id=6 AND ts=?',[T+timedelta(seconds=3)])
            for ident,bid,ask,mark in [(1,'3.98','4','3.99'),(6,'9.87','9.89','9.88')]:c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=? AND ts>=?',[bid,ask,mark,ident,T+timedelta(seconds=7)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['total_fees']),('completed_restricted',D('20391'),D(4)))
        self.assertTrue(any(o['symbol']=='RICH' and o['reason']=='capital_reduce_only' and o['time']==T+timedelta(seconds=4) for o in r['orders']))
        self.assertEqual(sum(d['reason']=='rich_cheap_package_entry' for d in self.read(out,'smile.json')['decisions']),1)

    def test_short_leg_loss_limit_uses_adverse_cover_cost_and_retains_delayed_hedge_close(self):
        self.spec['end']=option_fixture.stamp(8)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_px=14.98,ask_px=15,mark_px=14.99 WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=4)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19876'),D('-124'),D(6)))
        self.assertEqual([(f['symbol'],f['time']) for f in r['fills']],[('CALL',T+timedelta(seconds=2)),('RICH',T+timedelta(seconds=3)),('UNDERLYING',T+timedelta(seconds=4)),('CALL',T+timedelta(seconds=5)),('RICH',T+timedelta(seconds=6)),('UNDERLYING',T+timedelta(seconds=7))])
        self.assertTrue(any(d['reason']=='package_stop_exit' and d['time']==T+timedelta(seconds=4) for d in self.read(out,'smile.json')['decisions']))

    def test_boundary_censored_package_exit_is_reported_without_a_synthetic_fill(self):
        self.spec['end']=option_fixture.stamp(3)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=7.95,ask_px=7.97,mark_px=7.96 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=2)])
            c.execute('UPDATE live.quote SET bid_px=5.89,ask_px=5.91,mark_px=5.90 WHERE instrument_id=6 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['status'],r['final_cash'],r['total_fees']),('incomplete',D('19202'),D(1)))
        self.assertEqual([(f['symbol'],f['side']) for f in r['fills']],[('CALL','buy')])
        self.assertTrue(any(d['reason']=='censored_at_boundary' and d['proposed_reason']=='package_convergence_exit' and d['time']==T+timedelta(seconds=2) for d in self.read(out,'smile.json')['decisions']))

    def test_recovery_identities_do_not_collide_with_explicit_group_or_leg_names(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_qty=0 WHERE instrument_id=6 AND ts=?',[T+timedelta(seconds=2)])
        db.close()
        for kind in ('group','target'):
            with self.subTest(collision=kind):
                group='package-unwind-000001' if kind=='group' else 'entry';self.targets=[]
                for symbol,leg,quantity in [('CALL','cheap','1'),('RICH','rich','-1')]:
                    identity='package-unwind-000001-cheap' if kind=='target' and symbol=='CALL' else group+'-'+leg
                    self.targets.append(dict(id=identity,symbol=symbol,time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(1),expires_at=option_fixture.stamp(5),contracts=quantity,group_id=group,package_id=group,leg_id=leg,group_action='entry'))
                self.targets.sort(key=lambda t:(t['time'],t['id']))
                out=self.run_options('recovery-collision-'+kind);r=self.read(out,'result.json')
                self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(D('19994'),D('-6'),D(4)))
                self.assertTrue(all(q==0 for s,q in r['final_quantities']))
                identities=[t['id'] for t in r['package_targets']];self.assertEqual(len(identities),len(set(identities)))
                self.assertTrue(all(t['group_id']!=group for t in r['package_targets'] if t['group_action']=='unwind'))

    def test_generated_hedge_and_capital_targets_keep_unique_qualified_order_identity(self):
        for kind,identity in [('hedge','hedge-00000001'),('capital','capital-liquidation-00000001')]:
            with self.subTest(collision=kind):
                self.spec['hedge_policy']['execution_delay_seconds']=3 if kind=='hedge' else 1;self.targets=[]
                for symbol,leg,quantity in [('CALL','cheap','1'),('RICH','rich','-1')]:self.targets.append(dict(id=identity if symbol=='CALL' else 'a-rich',symbol=symbol,time=option_fixture.stamp(0),earliest_execution=option_fixture.stamp(1),expires_at=option_fixture.stamp(5),contracts=quantity,group_id='a',package_id='a',leg_id=leg,group_action='entry'))
                self.targets.sort(key=lambda t:(t['time'],t['id']))
                if kind=='capital':
                    db=DuckDBDatabase(self.dbpath,read_only=False)
                    with db.transaction(readonly=False) as c:c.execute('DELETE FROM live.quote WHERE instrument_id=1 AND ts>=? AND ts<?',[T+timedelta(seconds=3),T+timedelta(seconds=6)])
                    db.close()
                out=self.run_options('order-collision-'+kind);r=self.read(out,'result.json');packages=self.read(out,'packages.json')
                ids=[o['id'] for o in r['orders']];self.assertEqual(len(ids),len(set(ids)))
                self.assertTrue(all(o['symbol'] in ('CALL','RICH') for o in packages['orders']))
                self.assertTrue(all(o.get('group_id') is None for o in r['orders'] if o['symbol']=='UNDERLYING'))
                if kind=='capital':self.assertTrue(any(e['kind']=='liquidation_requested' and e['target_id']!=identity for e in r['capital_events']))

    def test_explicit_roll_entry_requires_later_expiry_before_any_account_posts(self):
        self.targets=[]
        for group,package,action,parent,decision,execute,cancel in [('a','a','entry',None,0,1,4),('a-roll','a','roll_exit','a',3,4,7),('b','b','roll_entry','a-roll',6,7,10)]:
            for symbol,leg,quantity in [('CALL','cheap','1'),('RICH','rich','-1')]:self.targets.append(dict(id=group+'-'+leg,symbol=symbol,time=option_fixture.stamp(decision),earliest_execution=option_fixture.stamp(execute),expires_at=option_fixture.stamp(cancel),contracts=quantity if action in ('entry','roll_entry') else '0',group_id=group,package_id=package,leg_id=leg,group_action=action,related_group_id=parent))
        with self.assertRaisesRegex(ValueError,'[Ll]ater.*expiry|expiry.*later'):self.run_options()
        self.assertEqual(list(self.root.glob('.option-run-*/result.json')),[])
