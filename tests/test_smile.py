"""Smile strategies through the current public option command and artifacts."""
import contextlib
import io
import json
import math
import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch
import test_options as fixture
from algoLibs.market_data.duckdb import DuckDBDatabase
from algoLibs.market_data.types import decode
from algoFarmBT.backtests.execute_momentum_backtest import main

T=fixture.T

def option_price(strike,sigma,seconds,rate=0,carry=0,days=365):
    # Independent analytic fixture, not the production Greek calculator.
    years=(days*86400-seconds)/(365*86400)
    d1=(math.log(100/strike)+(rate-carry+sigma*sigma/2)*years)/(sigma*math.sqrt(years))
    cdf=lambda x:(1+math.erf(x/math.sqrt(2)))/2
    return Decimal(str(100*math.exp(-carry*years)*cdf(d1)-strike*math.exp(-rate*years)*cdf(d1-sigma*math.sqrt(years))))

class SmileTests(unittest.TestCase):
    def setUp(self):
        fixture.OptionTests.setUp(self)
        expiry=(T+timedelta(days=365)).isoformat()
        self.spec['end']=fixture.stamp(5)
        self.spec['contracts'][0].update(expiry=expiry,settlement_time=expiry)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('DELETE FROM live.quote')
            c.execute('UPDATE public.instrument SET expiry_ts=? WHERE instrument_id=1',[T+timedelta(days=365)])
            for ident,strike in [(3,80),(4,110),(5,120)]:
                symbol='PEER'+str(strike);self.spec['contracts'].append(dict(self.spec['contracts'][0],symbol=symbol,instrument_id=ident,strike=str(strike)))
                c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,underlying_instrument_id,option_type,strike,expiry_ts,exercise_style,contract_size,lot_size,tick_size,asset_quote_id,settle_ccy_id) VALUES (?,'OPTION',2,'call',? ,?,'european',100,1,.01,10,10)",[ident,strike,T+timedelta(days=365)])
                c.execute('INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (?,1,?,100,1,.01,10)',[ident,symbol])
            for i in range(6):
                stamp=T+timedelta(seconds=i)
                for ident,strike in [(1,100),(3,80),(4,110),(5,120)]:
                    price=option_price(strike,.1 if ident==1 and i<3 else .2,i)
                    c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,?,1,?,1,?,?,?,?,?,?)',[stamp,ident,stamp,i,price-Decimal('.01'),price+Decimal('.01'),'10','10',price])
                c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,2,1,?,1,?,100,100,10,10,100)',[stamp,stamp,i])
        db.close()
        self.recipe=dict(schema='iv-smile-residual-v1',name='Synthetic cheap-to-reference convergence',candidate_symbols=['CALL'],reference_symbols=['PEER80','PEER110','PEER120'],reference_model='quadratic_iv_log_moneyness_v1',coordinate='log_strike_over_spot',peer_exclusion='leave_candidate_out',weighting='equal',outlier_policy='reject_invalid_only',minimum_peers=3,warmup_frames=2,refit_every_frames=1,entry_residual='.04',exit_residual='.005',contracts='1',max_positions=1,stop_loss_fraction='.50',max_hold_seconds=3600,min_time_to_expiry_seconds=60,roll_before_expiry_seconds=120,expiry_rule='nearest_eligible_expiry',tie_break='expiry_then_symbol',execution_delay_seconds=1,cancel_after_seconds=2,max_quote_age_seconds=1,max_frame_skew_seconds=1,pricing_model='black_scholes_merton',price_source='mid',risk_free_rate='0',dividend_yield='0',curve_observed_at=fixture.stamp(-100),curve_source='synthetic-flat-curves',fold_end_policy='mark_open_positions_independent_reset')

    def run_smile(self,name='run',extra=()):
        spec=self.root/'spec.json';recipe=self.root/'recipe.json'
        spec.write_text(json.dumps(self.spec));recipe.write_text(json.dumps(self.recipe))
        args=['options','--duckdb',str(self.dbpath),'--spec',str(spec),'--recipe',str(recipe),'--output',str(self.root/name),*map(str,extra)]
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):main(args)
        return self.root/name

    def read(self,out,name):return decode(json.loads((out/name).read_text()))

    def test_cheap_contract_enters_and_exits_on_reference_convergence(self):
        out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],r['total_fees']),(Decimal('10393'),Decimal('393'),Decimal('2')))
        self.assertEqual([f['time'] for f in r['fills']],[T+timedelta(seconds=2),T+timedelta(seconds=4)])
        trace=self.read(out,'smile.json')
        self.assertTrue(any(d['reason']=='cheap_entry' for d in trace['decisions']))
        self.assertTrue(any(d['reason']=='convergence_exit' for d in trace['decisions']))

    def test_smile_replay_recomputes_decisions_from_frozen_recipe_and_quotes(self):
        first=self.run_smile();second=self.root/'replay'
        self.dbpath.unlink()
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):main(['options','--replay',str(first),'--output',str(second)])
        for name in ('result.json','smile.json','report.json','research.json'):
            self.assertEqual(self.read(first,name),self.read(second,name),name)

    def test_time_exit_uses_actual_fill_time_when_smile_stays_cheap(self):
        self.recipe['max_hold_seconds']=1
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(3,6):
                price=option_price(100,.1,i)
                c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=1 AND ts=?',[price-Decimal('.01'),price+Decimal('.01'),price,T+timedelta(seconds=i)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],len(r['fills'])),(Decimal('9995'),Decimal('-5'),2))
        decisions=self.read(out,'smile.json')['decisions']
        self.assertEqual(next(d['time'] for d in decisions if d['reason']=='time_exit'),T+timedelta(seconds=3))

    def test_stop_exit_uses_actual_cost_basis_without_needing_a_valid_fit(self):
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute("UPDATE live.quote SET bid_px=.99,ask_px=1.01,mark_px=1 WHERE instrument_id=1 AND ts>=?",[T+timedelta(seconds=3)])
            c.execute('DELETE FROM live.quote WHERE instrument_id=3 AND ts>=?',[T+timedelta(seconds=2)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],r['realised_pnl'],len(r['fills'])),(Decimal('9697'),Decimal('-303'),2))
        self.assertTrue(any(d['reason']=='stop_exit' for d in self.read(out,'smile.json')['decisions']))

    def test_roll_exit_waits_for_actual_close_before_any_replacement(self):
        self.recipe['roll_before_expiry_seconds']=365*86400-3
        self.recipe['exit_residual']='0'
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(3,6):
                price=option_price(100,.1,i)
                c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=1 AND ts=?',[price-Decimal('.01'),price+Decimal('.01'),price,T+timedelta(seconds=i)])
        db.close();out=self.run_smile();r=self.read(out,'result.json')
        self.assertEqual((r['final_cash'],len(r['fills'])),(Decimal('9995'),2))
        self.assertTrue(any(d['reason']=='roll_exit' for d in self.read(out,'smile.json')['decisions']))
        self.assertEqual([f['side'] for f in r['fills']],['buy','sell'])

    def test_saved_smile_definition_previews_and_executes_identically_from_database_and_file(self):
        from test_backtest_definitions import DefinitionTests
        from uuid import uuid4
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate')
        key='smile-'+uuid4().hex
        saved=command('definitions','publish','--key',key,'--version',1,'--name','Synthetic smile','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json')
        exported=self.root/'definition.json';exported.write_text(json.dumps(saved))
        for name,flags in [('database',['--definition',key,'--definition-version',1]),('file',['--definition-file',exported])]:
            preview=self.root/(name+'-preview');out=self.root/name
            command('options',*flags,'--dry-run','--output',preview)
            self.assertFalse((preview/'result.json').exists())
            command('options',*flags,'--resolved-definition',preview/'resolved-definition.json','--output',out)
            for artifact in ('result.json','smile.json','report.json'):
                self.assertEqual(self.read(out,artifact),self.read(original,artifact),artifact)
            self.assertTrue((out/'resolved-definition.json').is_file())

    def test_option_profiles_are_frozen_through_existing_definition_visitors(self):
        from test_backtest_definitions import DefinitionTests
        from test_execution_profiles import cost_profile
        from uuid import uuid4
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate');references={}
        declarations={
            'execution_cost':('research_option_premium_cost_v1',{k:self.spec[k] for k in ('fee_rate','fixed_fee','settlement_fee','slippage_bps','max_quote_age_seconds')}),
            'account':('funded_option_cash_account_v1',dict(initial_cash='20000',cash_quantum='.01',initial_holdings={},desired_initial_allocations={})),
            'venue_rules':('option_contract_rules_v1',dict(contracts=self.spec['contracts'])),
            'allocation':('smile_fixed_contracts_v1',dict(contracts='1',max_positions=1))}
        for kind,(model,parameters) in declarations.items():
            profile=cost_profile();profile.update(model_id=model);profile['scope'].update(product='option',quote_currency='USD');profile['periods'][0]['parameters']=parameters
            key='profile-'+uuid4().hex;path=self.root/(kind+'.json');path.write_text(json.dumps(profile))
            command('profiles','publish','--key',key,'--version',1,'--name',kind,'--kind',kind,'--config',path)
            references[kind]=dict(key=key,version=1)
        refs=self.root/'refs.json';refs.write_text(json.dumps(references));key='profiled-smile-'+uuid4().hex
        saved=command('definitions','publish','--key',key,'--version',1,'--name','Profiled smile','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json','--profiles',refs)
        self.assertEqual(set(saved['configuration']['profiles']),set(declarations))
        preview=self.root/'preview';out=self.root/'saved'
        command('options','--definition',key,'--definition-version',1,'--dry-run','--output',preview)
        command('options','--definition',key,'--definition-version',1,'--resolved-definition',preview/'resolved-definition.json','--output',out)
        self.assertEqual(self.read(out,'result.json')['final_cash'],Decimal('20393'))
        overrides=self.root/'overrides.json';overrides.write_text(json.dumps(dict(spec=dict(initial_cash='30000'))))
        with self.assertRaisesRegex(ValueError,'conflict'):
            command('options','--definition',key,'--definition-version',1,'--overrides',overrides,'--dry-run','--output',self.root/'bad')

    def test_holdout_and_walk_forward_reuse_ordinary_option_accounts_and_replay_offline(self):
        import hashlib
        original=self.run_smile('original')
        for mode,length,count in [('holdout',4,1),('rolling',1,4)]:
            plan=dict(schema='chronological-validation-v2',name='Smile '+mode,hypothesis='Predeclared cheap residual convergence',capital_policy='independent_reset_accounts',selection_rule='frozen_recipe',recipe_sha256=hashlib.sha256((self.root/'recipe.json').read_bytes()).hexdigest(),inspected_through=None,prior_trials=dict(status='unknown'),statistics=dict(seed=23,block_days=2,replications=200,confidence=.95,iid_assumption=False,benchmark_annual_sharpe='0'),mode=mode,bounds=dict(start=fixture.stamp(0),end=fixture.stamp(5)),designation='development',window=dict(train_bars=1,test_bars=length,step_bars=length,gap_bars=0,partial_final_fold='drop'),feature_history_policy='restart_from_declared_warmup',max_evaluations=4)
            path=self.root/'plan.json';path.write_text(json.dumps(plan));preview=self.root/(mode+'-preview');out=self.root/mode
            flags=['validate','--snapshot',str(original/'market-data'),'--spec',str(self.root/'spec.json'),'--recipe',str(self.root/'recipe.json'),'--plan',str(path),'--portable']
            with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
                main([*flags,'--dry-run','--output',str(preview)])
                main([*flags,'--resolved-plan',str(preview/'resolved-plan.json'),'--output',str(out)])
                self.assertEqual([f['status'] for f in self.read(out,'validation.json')['folds']],['succeeded']*count)
                if mode=='holdout':self.assertEqual(self.read(out/'cases/fold-001/run','result.json')['final_cash'],Decimal('10393'))
                main(['validate','--replay',str(out),'--output',str(self.root/(mode+'-replay'))])
            self.assertEqual(self.read(self.root/(mode+'-replay'),'replay-verification.json')['status'],'verified')

    def test_saved_option_study_template_uses_the_same_validation_preview_and_runner(self):
        from test_backtest_definitions import DefinitionTests
        from uuid import uuid4
        import hashlib
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate');key='smile-'+uuid4().hex
        command('definitions','publish','--key',key,'--version',1,'--name','Smile','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json')
        plan=dict(schema='chronological-validation-v2',name='Saved smile holdout',hypothesis='Predeclared residual',capital_policy='independent_reset_accounts',selection_rule='frozen_recipe',recipe_sha256=hashlib.sha256((self.root/'recipe.json').read_bytes()).hexdigest(),inspected_through=None,prior_trials=dict(status='unknown'),statistics=dict(seed=23,block_days=2,replications=200,confidence=.95,iid_assumption=False,benchmark_annual_sharpe='0'),mode='holdout',bounds=dict(start=fixture.stamp(0),end=fixture.stamp(5)),designation='development',window=dict(train_bars=1,test_bars=4,step_bars=4,gap_bars=0,partial_final_fold='drop'),feature_history_policy='restart_from_declared_warmup',max_evaluations=4)
        path=self.root/'plan.json';path.write_text(json.dumps(plan));template='study-'+uuid4().hex
        saved=command('templates','publish','--key',template,'--version',1,'--name','Saved option study','--definition',key,'--definition-version',1,'--plan',path,'--portable')
        preview=self.root/'preview';out=self.root/'study'
        command('validate','--template',template,'--template-version',1,'--dry-run','--output',preview)
        command('validate','--template',template,'--template-version',1,'--resolved-plan',preview/'resolved-plan.json','--output',out)
        self.assertEqual(self.read(out/'cases/fold-001/run','result.json')['final_cash'],Decimal('10393'))
        self.assertEqual(self.read(out,'validation.json')['study_template']['key'],template)
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):main(['validate','--replay',str(out),'--output',str(self.root/'offline')])
        self.assertEqual(self.read(self.root/'offline','replay-verification.json')['status'],'verified')

    def test_pending_delayed_entry_is_not_replaced_before_its_first_fill(self):
        self.recipe.update(execution_delay_seconds=2,cancel_after_seconds=3)
        out=self.run_smile();result=self.read(out,'result.json')
        self.assertEqual([f['time'] for f in result['fills']],[T+timedelta(seconds=3)])
        trace=self.read(out,'smile.json')
        self.assertTrue(any(d['reason']=='pending_execution' for d in trace['decisions']))

    def test_reports_separate_exact_account_pnl_and_approximate_greek_attribution(self):
        out=self.run_smile();research=self.read(out,'research.json')
        smile=research['sections']['smile'];exposure=next(e for e in smile['exposures'] if e['time']==T+timedelta(seconds=2))
        self.assertAlmostEqual(float(exposure['delta']),51.99388,places=4)
        # Existing calculator uses finite-difference Greeks; analytic vega is 39.84439.
        self.assertAlmostEqual(float(exposure['vega']),39.84439,places=3)
        self.assertEqual(exposure['positions'][0]['quantity'],Decimal('1'))
        attribution=smile['attribution']
        self.assertEqual(sum((r['exact_nav_change'] for r in attribution),Decimal(0)),Decimal('393'))
        self.assertEqual(sum((r['fees'] for r in attribution),Decimal(0)),Decimal('2'))
        for row in attribution:
            self.assertEqual(row['approximate_greek_pnl']+row['residual'],row['exact_nav_change'])
        import openpyxl
        workbook=openpyxl.load_workbook(out/'report.xlsx',read_only=True)
        try:self.assertTrue({'Smile Fits','Smile Decisions','Option Exposure','Greek Attribution'}<=set(workbook.sheetnames))
        finally:workbook.close()

    def test_smile_registry_receipt_preserves_resolved_recipe_and_reconciles_offline(self):
        from test_backtest_definitions import DefinitionTests
        command=lambda *args:DefinitionTests.command(self,*args)
        out=self.run_smile();result=(out/'result.json').read_bytes();trace=(out/'smile.json').read_bytes()
        receipts=[p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json'))]
        self.assertEqual(len(receipts),1);receipt=json.loads(receipts[0].read_text());record=receipt['record']
        self.assertNotIn('validation_error',record['snapshot']['resolved'])
        self.assertEqual(record['snapshot']['resolved']['recipe']['schema'],'iv-smile-residual-v1')
        command('definitions','migrate');command('runs','reconcile','--receipt',receipts[0])
        actual=command('runs','show','--id',record['run_id'])
        self.assertEqual((actual['execution_status'],actual['publication_status']),('succeeded','published'))
        self.assertEqual((out/'result.json').read_bytes(),result);self.assertEqual((out/'smile.json').read_bytes(),trace)

    def test_nonzero_carry_inversion_and_fit_inputs_are_explicit_and_reproducible(self):
        self.recipe.update(risk_free_rate='.03',dividend_yield='.02')
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for i in range(6):
                for ident,strike in [(1,100),(3,80),(4,110),(5,120)]:
                    price=option_price(strike,.1 if ident==1 and i<3 else .2,i,.03,.02)
                    c.execute('UPDATE live.quote SET bid_px=?,ask_px=?,mark_px=? WHERE instrument_id=? AND ts=?',[price-Decimal('.01'),price+Decimal('.01'),price,ident,T+timedelta(seconds=i)])
        db.close();out=self.run_smile();point=self.read(out,'smile.json')['points'][1]
        self.assertAlmostEqual(float(point['iv']),.1,places=7);self.assertAlmostEqual(float(point['reference_iv']),.2,places=7)
        self.assertEqual([p['symbol'] for p in point['fit_inputs']],['PEER80','PEER110','PEER120'])
        self.assertEqual(len(point['fit_input_sha256']),64)
        self.assertEqual(point['pricing_assumptions']['dividend_yield'],.02)
        self.assertEqual(point['input_provenance']['price_source'],'mid')
        self.assertEqual(point['input_provenance']['curve_source'],'synthetic-flat-curves')

    def test_future_chain_changes_cannot_rewrite_earlier_fits_decisions_or_fills(self):
        first=self.run_smile('first');db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            c.execute('UPDATE live.quote SET bid_px=bid_px*1.2,ask_px=ask_px*1.2,mark_px=mark_px*1.2 WHERE instrument_id<>2 AND ts>=?',[T+timedelta(seconds=3)])
        db.close();second=self.run_smile('second');cutoff=T+timedelta(seconds=3)
        for kind in ('points','decisions'):
            before=lambda out:[r for r in self.read(out,'smile.json')[kind] if r['time']<cutoff]
            self.assertEqual(before(first),before(second),kind)
        fills=lambda out:[f for f in self.read(out,'result.json')['fills'] if f['time']<cutoff]
        self.assertEqual(fills(first),fills(second));self.assertEqual(len(fills(first)),1)

    def test_unusable_fit_state_retains_no_trade_reasons_without_ordering(self):
        original=self.dbpath.read_bytes()
        for name,sql,reason in [('peers','DELETE FROM live.quote WHERE instrument_id=3','insufficient_peers'),('invalid','UPDATE live.quote SET bid_px=199,ask_px=201,mark_px=200 WHERE instrument_id=1','invalid_iv_or_inputs'),('stale','DELETE FROM live.quote WHERE instrument_id=3 AND ts>\'2026-01-01T00:00:00Z\'','insufficient_peers')]:
            with self.subTest(name=name):
                self.recipe['max_quote_age_seconds']=0 if name=='stale' else 1
                self.dbpath.write_bytes(original);db=DuckDBDatabase(self.dbpath,read_only=False)
                with db.transaction(readonly=False) as c:c.execute(sql)
                db.close();out=self.run_smile(name)
                self.assertEqual(self.read(out,'result.json')['fills'],[])
                self.assertTrue(any(p['reason']==reason for p in self.read(out,'smile.json')['points']))
        self.dbpath.write_bytes(original);self.recipe['warmup_frames']=100;self.recipe['max_quote_age_seconds']=1;out=self.run_smile('warmup')
        self.assertEqual(self.read(out,'result.json')['fills'],[])
        self.assertTrue(all(d['reason']=='warmup' for d in self.read(out,'smile.json')['decisions'][:-1]))

    def test_failed_roll_close_keeps_old_holding_and_blocks_the_new_contract(self):
        self.spec['end']=fixture.stamp(8);self.recipe['roll_before_expiry_seconds']=365*86400-3
        self.recipe['candidate_symbols'].append('NEXT');self.recipe['reference_symbols']+=['NEXT80','NEXT110','NEXT120']
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:
            for old in list(self.spec['contracts']):
                new=dict(old,instrument_id=old['instrument_id']+10,symbol='NEXT' if old['symbol']=='CALL' else old['symbol'].replace('PEER','NEXT'),expiry=(T+timedelta(days=730)).isoformat(),settlement_time=(T+timedelta(days=730)).isoformat());self.spec['contracts'].append(new)
                c.execute("INSERT INTO public.instrument (instrument_id,instrument_class,underlying_instrument_id,option_type,strike,expiry_ts,exercise_style,contract_size,lot_size,tick_size,asset_quote_id,settle_ccy_id) VALUES (?,'OPTION',2,'call',?,?,'european',100,1,.01,10,10)",[new['instrument_id'],new['strike'],T+timedelta(days=730)])
                c.execute('INSERT INTO public.venue_instrument (instrument_id,venue_id,venue_symbol,contract_size,lot_size,tick_size,price_ccy_id) VALUES (?,1,?,100,1,.01,10)',[new['instrument_id'],new['symbol']])
            c.execute('DELETE FROM live.quote')
            for i in range(9):
                for contract in self.spec['contracts']:
                    price=option_price(float(contract['strike']),.1 if contract['symbol'] in ('CALL','NEXT') else .2,i,days=365 if contract['instrument_id']<10 else 730)
                    c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,?,1,?,1,?,?,?,?,?,?)',[T+timedelta(seconds=i),contract['instrument_id'],T+timedelta(seconds=i),i,price-Decimal('.01'),price+Decimal('.01'),'10','10',price])
                c.execute('INSERT INTO live.quote (ts,instrument_id,venue_id,recv_ts,feed_epoch,feed_seq,bid_px,ask_px,bid_qty,ask_qty,mark_px) VALUES (?,2,1,?,1,?,100,100,10,10,100)',[T+timedelta(seconds=i),T+timedelta(seconds=i),i])
        db.close();successful=self.run_smile('successful-roll');fills=self.read(successful,'result.json')['fills']
        self.assertEqual([(f['symbol'],f['side'],f['time']) for f in fills],[('CALL','buy',T+timedelta(seconds=2)),('CALL','sell',T+timedelta(seconds=4)),('NEXT','buy',T+timedelta(seconds=5))])
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_qty=0 WHERE instrument_id=1 AND ts>=?',[T+timedelta(seconds=4)])
        db.close();failed=self.run_smile('failed-roll');result=self.read(failed,'result.json')
        self.assertEqual([(f['symbol'],f['side']) for f in result['fills']],[('CALL','buy')])
        self.assertEqual((dict(result['final_quantities'])['CALL'],dict(result['final_quantities'])['NEXT']),(Decimal(1),Decimal(0)))

    def test_unknown_model_future_curve_and_changed_replay_recipe_fail_before_accounts(self):
        from copy import deepcopy
        original=deepcopy(self.recipe)
        for name,changes in [('model',dict(reference_model='unregistered_surface')),('curve',dict(curve_observed_at=fixture.stamp(1))),('unknown',dict(undocumented_default=True))]:
            with self.subTest(name=name):
                self.recipe=dict(original,**changes)
                with self.assertRaises((ValueError,TypeError)):self.run_smile(name)
                self.assertFalse((self.root/name/'result.json').exists())
        self.recipe=original;out=self.run_smile('valid');(out/'recipe.json').write_text('{}')
        with patch.dict(os.environ,{'postgres_url':''}),self.assertRaisesRegex(ValueError,'hash mismatch'):
            main(['options','--replay',str(out),'--output',str(self.root/'tampered')])
        self.assertFalse((self.root/'tampered/result.json').exists())

    def test_recipe_policies_require_exact_types(self):
        from copy import deepcopy
        original=deepcopy(self.recipe)
        for field,value in [('max_positions',True),('refit_every_frames',True),('name',123),('curve_source',123)]:
            with self.subTest(field=field):
                self.recipe=dict(original,**{field:value})
                with self.assertRaises(ValueError):self.run_smile(field)

    def test_declared_historical_universe_survives_expiry_in_later_folds(self):
        import hashlib
        self.spec['contract_universe_policy']='declared_history_and_active_v1'
        for contract in self.spec['contracts']:contract.update(expiry=fixture.stamp(3),settlement_time=fixture.stamp(3))
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute("UPDATE public.instrument SET expiry_ts=? WHERE instrument_class='OPTION'",[T+timedelta(seconds=3)])
        db.close();original=self.run_smile('original')
        plan=dict(schema='chronological-validation-v2',name='Expiring universe',hypothesis='No eligible contract after expiry',capital_policy='independent_reset_accounts',selection_rule='frozen_recipe',recipe_sha256=hashlib.sha256((self.root/'recipe.json').read_bytes()).hexdigest(),inspected_through=None,prior_trials=dict(status='unknown'),statistics=dict(seed=23,block_days=2,replications=200,confidence=.95,iid_assumption=False,benchmark_annual_sharpe='0'),mode='rolling',bounds=dict(start=fixture.stamp(0),end=fixture.stamp(5)),designation='development',window=dict(train_bars=1,test_bars=1,step_bars=1,gap_bars=0,partial_final_fold='drop'),feature_history_policy='restart_from_declared_warmup',max_evaluations=4)
        path=self.root/'plan.json';path.write_text(json.dumps(plan));preview=self.root/'preview';out=self.root/'study'
        flags=['validate','--snapshot',str(original/'market-data'),'--spec',str(self.root/'spec.json'),'--recipe',str(self.root/'recipe.json'),'--plan',str(path),'--portable']
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            main([*flags,'--dry-run','--output',str(preview)])
            main([*flags,'--resolved-plan',str(preview/'resolved-plan.json'),'--output',str(out)])
        self.assertEqual([f['status'] for f in self.read(out,'validation.json')['folds']],['succeeded']*4)
        last=self.read(out/'cases/fold-004/run','result.json')
        self.assertEqual((last['final_cash'],last['fills']),(Decimal('10000'),[]))
        self.spec['start']=fixture.stamp(4);self.spec.pop('contract_universe_policy')
        with self.assertRaisesRegex(ValueError,'expired'):self.run_smile('strict-active-universe')

    def test_replay_requires_the_frozen_numerical_environment_before_execution(self):
        out=self.run_smile();settings=json.loads((out/'option-settings.json').read_text())
        self.assertEqual(settings['pricing_environment']['float_dtype'],'float64')
        self.assertIn('numpy',settings['pricing_environment']['libraries'])
        with patch('importlib.metadata.version',return_value='9.9.9'),patch.dict(os.environ,{'postgres_url':''}),self.assertRaisesRegex(ValueError,'pricing environment'):
            main(['options','--replay',str(out),'--output',str(self.root/'different-runtime')])
        self.assertFalse((self.root/'different-runtime').exists())

    def test_exported_option_definition_requires_a_profile_mapping(self):
        from test_backtest_definitions import DefinitionTests
        from algoFarmBT.backtests.definitions import canonical
        from uuid import uuid4
        import hashlib
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate');key='smile-'+uuid4().hex
        saved=command('definitions','publish','--key',key,'--version',1,'--name','Smile','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json')
        saved['configuration']['profiles']=False;saved.pop('content_sha256');saved['content_sha256']=hashlib.sha256(canonical(saved).encode()).hexdigest()
        path=self.root/'bad-definition.json';path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError,'profile'):
            command('options','--definition-file',path,'--dry-run','--output',self.root/'bad-preview')

    def test_frozen_smile_math_does_not_depend_on_callers_decimal_context(self):
        from decimal import localcontext,ROUND_DOWN
        first=self.run_smile('normal')
        with localcontext() as ctx:
            ctx.prec=6;ctx.rounding=ROUND_DOWN
            second=self.run_smile('other-context')
        for name in ('result.json','smile.json','report.json','research.json'):
            self.assertEqual(self.read(first,name),self.read(second,name),name)

    def test_entry_delay_and_pending_validity_stop_at_the_roll_boundary(self):
        original=self.dbpath.read_bytes();self.recipe.update(roll_before_expiry_seconds=365*86400-3,cancel_after_seconds=4)
        for name,delay,missing in [('delay-reaches-roll',2,False),('quote-arrives-at-roll',1,True)]:
            with self.subTest(name=name):
                self.dbpath.write_bytes(original);self.recipe['execution_delay_seconds']=delay
                if missing:
                    db=DuckDBDatabase(self.dbpath,read_only=False)
                    with db.transaction(readonly=False) as c:c.execute('DELETE FROM live.quote WHERE instrument_id=1 AND ts=?',[T+timedelta(seconds=2)])
                    db.close()
                result=self.read(self.run_smile(name),'result.json')
                self.assertEqual((result['fills'],result['final_cash']),( [],Decimal('10000')))

    def test_saved_preview_rejects_a_valid_snapshot_swapped_during_copy(self):
        from test_backtest_definitions import DefinitionTests
        from uuid import uuid4
        import shutil
        command=lambda *args:DefinitionTests.command(self,*args)
        original=self.run_smile('original');command('definitions','migrate');key='smile-'+uuid4().hex
        saved=command('definitions','publish','--key',key,'--version',1,'--name','Smile','--snapshot',original/'market-data','--spec',self.root/'spec.json','--recipe',self.root/'recipe.json')
        exported=self.root/'definition.json';exported.write_text(json.dumps(saved));preview=self.root/'preview'
        command('options','--definition-file',exported,'--dry-run','--output',preview)
        db=DuckDBDatabase(self.dbpath,read_only=False)
        with db.transaction(readonly=False) as c:c.execute('UPDATE live.quote SET bid_px=bid_px*1.1,ask_px=ask_px*1.1,mark_px=mark_px*1.1 WHERE instrument_id=1')
        db.close();replacement=self.run_smile('replacement')
        self.assertNotEqual(self.read(original,'result.json')['spec']['data_id'],self.read(replacement,'result.json')['spec']['data_id'])
        copytree=shutil.copytree;swaps=[]
        def swapped_copy(source,destination,*args,**kwargs):
            if Path(source).resolve()==(original/'market-data').resolve() and Path(destination).name=='market-data':
                swaps.append(True);return copytree(replacement/'market-data',destination,*args,**kwargs)
            return copytree(source,destination,*args,**kwargs)
        out=self.root/'saved-race'
        with patch('shutil.copytree',side_effect=swapped_copy),self.assertRaisesRegex(ValueError,'identity'):
            command('options','--definition-file',exported,'--resolved-definition',preview/'resolved-definition.json','--output',out)
        self.assertTrue(swaps);self.assertFalse(out.exists())
