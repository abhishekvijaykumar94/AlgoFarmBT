"""Versioned studies through the existing public command and real repositories."""
import hashlib
import json
import os
import unittest
from copy import deepcopy
from uuid import uuid4
from algoLibs.market_data.types import decode
import test_backtest_definitions as definition_fixture
import test_walk_forward as fixture


@unittest.skipUnless(os.environ.get('ALGOFARM_TEST_POSTGRES_URL'),'Requires isolated PostgreSQL')
class StudyTemplateTests(unittest.TestCase):
    setUp=fixture.WalkForwardTests.setUp
    inputs=fixture.WalkForwardTests.inputs
    command=definition_fixture.DefinitionTests.command
    publish_definition=definition_fixture.DefinitionTests.publish

    def publish_template(self,*,portable=False,recipe_changes=None,definition_options=(),**changes):
        definition=self.publish_definition(*definition_options,recipe_changes=recipe_changes)
        self.plan['recipe_sha256']=hashlib.sha256(self.recipe.read_bytes()).hexdigest()
        self.plan.update(changes);self.plan_path.write_text(json.dumps(self.plan))
        self.template_key='study-'+uuid4().hex
        template=self.command('templates','publish','--key',self.template_key,'--version',1,
            '--name','Known holdout template','--definition',definition['key'],'--definition-version',1,
            '--plan',self.plan_path,*(['--portable'] if portable else []))
        return template

    def study(self,name='study',*options):
        preview=self.root/(name+'-preview');output=self.root/name
        self.command('validate','--template',self.template_key,'--template-version',1,
                     '--dry-run','--output',preview,*options)
        self.command('validate','--template',self.template_key,'--template-version',1,
                     '--resolved-plan',preview/'resolved-plan.json','--output',output,*options)
        return output

    def test_postgres_template_holdout_matches_existing_file_validation(self):
        saved=self.publish_template()
        self.assertEqual(self.command('templates','show','--key',self.template_key,'--version',1),saved)
        preview=self.root/'preview';actual=self.root/'actual'
        self.command('validate','--template',self.template_key,'--template-version',1,'--dry-run','--output',preview)
        frozen=decode(json.loads((preview/'resolved-plan.json').read_text()))
        self.assertEqual(frozen['evaluation_count'],1)
        self.assertEqual(len(frozen['folds']),1)
        self.command('validate','--template',self.template_key,'--template-version',1,
                     '--resolved-plan',preview/'resolved-plan.json','--output',actual)
        self.assertEqual(decode(json.loads((actual/'validation.json').read_text()))['folds'][0]['status'],'succeeded')
        control=self.root/'control';control_preview=self.root/'control-preview'
        for output,options in [(control_preview,['--dry-run']),(control,['--resolved-plan',str(control_preview/'resolved-plan.json')])]:
            self.command('validate','--snapshot',self.prices,'--spec',actual/'common/spec.json',
                '--recipe',actual/'common/recipe.json','--plan',actual/'common/plan.json','--duckdb',self.path,
                '--output',output,*options)
        for name in ('result.json','targets.json','report.json','signals.json'):
            self.assertEqual(decode(json.loads((actual/'cases/fold-001/run'/name).read_text())),
                             decode(json.loads((control/'cases/fold-001/run'/name).read_text())),name)
        self.assertTrue((actual/'validation.xlsx').is_file())
        access=decode(json.loads((actual/'cases/fold-001/run/data-access.json').read_text()))
        self.assertIn('DataRequest.accept',access['route'])

    def test_portable_template_replay_retains_identity_without_postgres_or_original_sources(self):
        template=self.publish_template(portable=True)
        study=self.study()
        self.assertEqual(json.loads((study/'common/template.json').read_text()),template)
        receipt=json.loads((study/'common/resolved-template.json').read_text())
        self.assertEqual(receipt['template'],template)
        self.path.rename(self.root/'unavailable.duckdb')
        self.prices.rename(self.root/'unavailable-prices')
        self.spec.unlink();self.recipe.unlink();self.plan_path.unlink()
        from unittest.mock import patch
        from algoFarmBT.backtests.execute_momentum_backtest import main
        import contextlib,io
        replay=self.root/'replay'
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            main(['validate','--replay',str(study),'--output',str(replay)])
        self.assertEqual((study/'common/resolved-template.json').read_bytes(),(replay/'common/resolved-template.json').read_bytes())
        for name in ('result.json','targets.json','report.json','signals.json'):
            self.assertEqual((study/'cases/fold-001/run'/name).read_bytes(),(replay/'cases/fold-001/run'/name).read_bytes(),name)

    def test_parquet_registration_is_frozen_and_stale_files_fail_before_preview(self):
        self.inputs();exported=self.root/'bars.parquet'
        with self.database.transaction(readonly=False) as connection:
            connection.execute('COPY public.md_bar TO ? (FORMAT PARQUET)',[str(exported)])
        self.database.close()
        mapping=self.root/'registration.json';mapping.write_text(json.dumps({'public.md_bar':[str(exported)]}))
        self.command('definitions','migrate')
        key='parquet-'+uuid4().hex
        definition=self.command('definitions','publish','--key',key,'--version',1,'--name','Parquet input',
            '--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,'--parquet',mapping)
        self.template_key='study-'+uuid4().hex
        template=self.command('templates','publish','--key',self.template_key,'--version',1,'--name','Parquet holdout',
            '--definition',key,'--definition-version',1,'--plan',self.plan_path)
        mapping.unlink()
        actual=self.study('parquet')
        self.assertEqual(definition['configuration']['inputs']['market']['mapping'],{'public.md_bar':[str(exported.resolve())]})
        self.assertEqual(template['configuration']['data_contract']['dataset'],'public.md_bar')
        self.assertTrue((actual/'cases/fold-001/run/data-access.json').is_file())
        with exported.open('ab') as stream:stream.write(b'changed')
        preview=self.root/'stale'
        with self.assertRaisesRegex(ValueError,'source identity'):
            self.command('validate','--template',self.template_key,'--template-version',1,'--dry-run','--output',preview)
        self.assertFalse(preview.exists())

    def test_multifold_grid_database_and_file_templates_match_finances_and_workbooks(self):
        from test_spot_inputs import T,H
        template=self.publish_template(portable=True,
            recipe_changes=dict(warmup_bars=16,horizons=[[2,8,'1']],rv_fast_span=4,rv_slow_span=8,signal_span=3,smoothing_span=3),
            schema='chronological-validation-v3',selection_rule='training_rank',capital_policy='continuous_account',
            mode='rolling',bounds=dict(start=(T+48*H).isoformat(),end=(T+129*H).isoformat()),
            window=dict(train_bars=48,test_bars=16,step_bars=16,gap_bars=1,partial_final_fold='drop'),max_evaluations=7,
            selection=dict(rule='training_rank',objective='net_return',minimum_complete_training_days=1,
                tie_break='resolved_recipe_sha256_ascending',candidate_failure_policy='fail_fold',
                search=dict(method='grid',parameters=dict(smoothing_span=[2,3]))))
        database=self.study('database')
        exported=self.root/'template.json';exported.write_text(json.dumps(template))
        file_preview=self.root/'file-preview';file_run=self.root/'file-run'
        for output,options in [(file_preview,['--dry-run']),(file_run,['--resolved-plan',str(file_preview/'resolved-plan.json')])]:
            self.command('validate','--template-file',exported,'--output',output,*options)
        a=decode(json.loads((database/'validation.json').read_text()));b=decode(json.loads((file_run/'validation.json').read_text()))
        self.assertEqual(a['candidate_search'],b['candidate_search'])
        self.assertEqual(a['candidate_search']['summary']['candidate_count'],2)
        self.assertEqual(a['candidate_search']['summary']['planned_evaluation_count'],7)
        self.assertEqual(len(a['folds']),2)
        self.assertEqual(a['continuous']['status'],'succeeded')
        self.assertEqual(a['continuous']['metrics'],b['continuous']['metrics'])
        for fold in a['selections']:
            self.assertEqual(a['selections'][fold]['selected_recipe_sha256'],b['selections'][fold]['selected_recipe_sha256'])
            self.assertEqual([t['score'] for t in a['selections'][fold]['trials']],
                             [t['score'] for t in b['selections'][fold]['trials']])
        for folder in database.glob('cases/**/run'):
            for name in ('result.json','targets.json','report.json','signals.json'):
                self.assertEqual((folder/name).read_bytes(),(file_run/folder.relative_to(database)/name).read_bytes())
        self.assertEqual(a['study_template']['sha256'],template['content_sha256'])
        import pandas as pd
        books=[pd.read_excel(folder/'validation.xlsx',sheet_name=None) for folder in (database,file_run)]
        self.assertEqual(set(books[0]),set(books[1]))
        for sheet in books[0]:
            frames=[]
            for book in books:
                frame=book[sheet].drop(columns=['run_id','performed_at'],errors='ignore')
                if sheet=='Continuous account':frame=frame[frame['metric']!='run_id'].reset_index(drop=True)
                frames.append(frame)
            pd.testing.assert_frame_equal(*frames,obj=sheet)
        self.assertIn('study_template.key',set(books[0]['Run details']['metric']))

    def test_template_versions_are_immutable_and_stale_preview_versions_fail(self):
        template=self.publish_template();definition=template['configuration']['definition']
        args=['templates','publish','--key',self.template_key,'--name','Known holdout template',
              '--definition',definition['key'],'--definition-version',1,'--plan',self.plan_path]
        self.assertEqual(self.command(*args,'--version',1),template)
        with self.assertRaisesRegex(ValueError,'different content'):
            self.command(*args,'--version',1,'--portable')
        preview=self.root/'preview'
        self.command('validate','--template',self.template_key,'--template-version',1,'--dry-run','--output',preview)
        newer=self.command(*args,'--version',2)
        self.assertEqual(newer['version'],2)
        destination=self.root/'stale'
        with self.assertRaisesRegex(ValueError,'Frozen resolved plan'):
            self.command('validate','--template',self.template_key,'--template-version',2,
                         '--resolved-plan',preview/'resolved-plan.json','--output',destination)
        self.assertFalse(destination.exists())

    def test_changed_template_or_qualified_universe_is_rejected_before_preview(self):
        template=self.publish_template()
        path=self.root/'template.json'
        for i,field in enumerate(('checksum','universe','availability')):
            changed=deepcopy(template)
            if field=='checksum':changed['name']='Unapproved edit'
            else:
                contract=changed['configuration']['data_contract']
                if field=='universe':contract['universe'][0]['instrument_id']=999
                else:contract['availability_policy']='observed_hourly_preserve_state_v1'
                from algoFarmBT.backtests.definitions import canonical
                changed.pop('content_sha256');changed['content_sha256']=hashlib.sha256(canonical(changed).encode()).hexdigest()
            path.write_text(json.dumps(changed));destination=self.root/('invalid-'+str(i))
            with self.subTest(field=field),self.assertRaises(ValueError):
                self.command('validate','--template-file',path,'--dry-run','--output',destination)
            self.assertFalse(destination.exists())

    def test_overrides_and_existing_benchmark_diagnostics_are_frozen(self):
        report=self.root/'report.json'
        weights=dict(BTCUSDT='0.1',ETHUSDT='0.1',SOLUSDT='0.1')
        report.write_text(json.dumps(dict(fixed_reference_weights=weights,report_context=dict(research_label='technical-integration'))))
        self.publish_template(definition_options=('--trace','--execution-delay-bars',1,'--report-config',report))
        overrides=self.root/'overrides.json'
        overrides.write_text(json.dumps(dict(recipe=dict(vol_target='0.25'),plan=dict(name='Explicit override'))))
        output=self.study('overridden','--overrides',overrides)
        receipt=json.loads((output/'common/resolved-template.json').read_text())
        self.assertEqual(receipt['configuration']['recipe']['vol_target'],'0.25')
        self.assertEqual(receipt['plan']['name'],'Explicit override')
        child=output/'cases/fold-001/run'
        self.assertTrue((child/'calculation-trace.jsonl').is_file())
        self.assertTrue((child/'execution-trace.jsonl').is_file())
        self.assertTrue((child/'benchmarks.json').is_file())
        details=decode(json.loads((child/'research.json').read_text()))['run_details']['context']
        self.assertEqual(details['research_label'],'technical-integration')
        self.assertEqual(details['benchmark_declaration']['fixed_reference'],weights)
        self.assertEqual(details['execution_schedule']['delay_bars'],1)
        overrides.write_text(json.dumps(dict(recipe=dict(vol_target='0.75'))))
        with self.assertRaisesRegex(ValueError,'Frozen resolved plan'):
            self.command('validate','--template',self.template_key,'--template-version',1,
                '--overrides',overrides,'--resolved-plan',self.root/'overridden-preview/resolved-plan.json','--output',self.root/'changed')

    def test_template_publication_reuses_existing_validation_limits(self):
        template=self.publish_template();definition=template['configuration']['definition']
        changes=[dict(max_evaluations=0),dict(max_evaluations=99999),dict(feature_history_policy='full_sample'),
                 dict(retention='compact'),dict(schema='chronological-validation-v1')]
        for i,change in enumerate(changes):
            plan=json.loads(self.plan_path.read_text());plan.update(change)
            path=self.root/'invalid-plan.json';path.write_text(json.dumps(plan))
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.command('templates','publish','--key','invalid-'+uuid4().hex,'--version',1,'--name','Invalid template',
                    '--definition',definition['key'],'--definition-version',1,'--plan',path)

    def test_resealed_template_attribution_must_match_the_immutable_receipt(self):
        self.publish_template(portable=True);study=self.study()
        from algoLibs.market_data.types import encode
        path=study/'resolved-plan.json';frozen=decode(json.loads(path.read_text()))
        frozen['options']['report_context']['study_template']['version']=999
        path.write_text(json.dumps(encode(frozen)))
        path.with_suffix('.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest())
        path=study/'manifest.json';manifest=decode(json.loads(path.read_text()))
        for name in manifest['files']:manifest['files'][name]=hashlib.sha256((study/name).read_bytes()).hexdigest()
        path.write_text(json.dumps(encode(manifest)))
        (study/'manifest.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError,'template attribution'):
            self.command('validate','--replay',study,'--output',self.root/'invalid-replay')
        self.assertFalse((self.root/'invalid-replay').exists())

    def test_frozen_profile_validity_must_cover_training_accounts_as_well_as_test(self):
        from test_spot_inputs import T,H
        import test_execution_profiles as profiles
        config=profiles.cost_profile()
        config['periods'][0].update(valid_from=(T+529*H).isoformat(),valid_to=(T+537*H).isoformat())
        profile=profiles.ProfileTests.publish_profile(self,config)
        refs=self.root/'profiles.json';refs.write_text(json.dumps({'execution_cost':dict(key=profile['key'],version=1)}))
        definition=self.publish_definition('--profiles',refs)
        self.plan.update(selection_rule='training_rank',selection=dict(rule='training_rank',objective='net_return',
            minimum_complete_training_days=1,tie_break='resolved_recipe_sha256_ascending',candidate_failure_policy='fail_fold',
            candidates=[dict(id='declared',recipe_overrides=dict(vol_target='0.25'))]))
        self.plan_path.write_text(json.dumps(self.plan))
        with self.assertRaisesRegex(ValueError,'validity period'):
            self.command('templates','publish','--key','invalid-'+uuid4().hex,'--version',1,'--name','Out-of-period training',
                '--definition',definition['key'],'--definition-version',1,'--plan',self.plan_path)

    def test_resealed_report_context_cannot_relabel_the_frozen_template_or_profiles(self):
        self.publish_template(portable=True);study=self.study()
        from algoLibs.market_data.types import encode
        original=decode(json.loads((study/'resolved-plan.json').read_text()))
        for i,change in enumerate([dict(research_label='Forged research label'),dict(profiles={}),
                                   dict(allocation_account=dict(initial_cash='999999'))]):
            path=study/'resolved-plan.json';frozen=deepcopy(original)
            frozen['options']['report_context'].update(change)
            path.write_text(json.dumps(encode(frozen)))
            path.with_suffix('.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest())
            path=study/'manifest.json';manifest=decode(json.loads(path.read_text()))
            for name in manifest['files']:manifest['files'][name]=hashlib.sha256((study/name).read_bytes()).hexdigest()
            path.write_text(json.dumps(encode(manifest)))
            (study/'manifest.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest())
            output=self.root/('relabeled-'+str(i))
            with self.subTest(change=change),self.assertRaisesRegex(ValueError,'report context'):
                self.command('validate','--replay',study,'--output',output)
            self.assertFalse(output.exists())


if __name__=='__main__':unittest.main()
