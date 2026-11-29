"""Run provenance through public callers, retained exports and real PostgreSQL."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
import contextlib
import io
import test_backtest_definitions as fixture
import test_study_templates as studies
import test_allocation_account_profiles as accounts


@unittest.skipUnless(os.environ.get('ALGOFARM_TEST_POSTGRES_URL'), 'Requires isolated PostgreSQL')
class RunRegistryTests(unittest.TestCase):
    setUp = fixture.DefinitionTests.setUp
    inputs = fixture.DefinitionTests.inputs
    command = fixture.DefinitionTests.command
    publish = fixture.DefinitionTests.publish
    publish_definition = fixture.DefinitionTests.publish
    publish_template = studies.StudyTemplateTests.publish_template
    study = studies.StudyTemplateTests.study
    quote_source = accounts.AllocationAccountTests.quote_source

    def ordinary(self):
        self.publish()
        preview=self.root/'preview';output=self.root/'run'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--dry-run','--output',preview)
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--resolved-definition',preview/'resolved-definition.json','--output',output)
        return output

    def test_completed_definition_run_is_searchable_with_exact_canonical_summary(self):
        output=self.ordinary()
        rows=self.command('runs','list','--definition',self.key,'--version',1,'--status','succeeded')
        self.assertEqual(len(rows),1)
        record=self.command('runs','show','--id',rows[0]['run_id'])
        self.assertEqual(record,rows[0])
        self.assertEqual(record['publication_status'],'published')
        self.assertEqual(record['artifact_uri'],str(output.resolve()))
        self.assertEqual(record['summary'],json.loads((output/'report.json').read_text()))
        self.assertEqual(record['manifest_sha256'],(output/'manifest.sha256').read_text().strip())
        self.assertEqual(record['snapshot']['attachments']['definition.json']['content']['key'],self.key)
        self.assertEqual(record['snapshot']['inputs']['config']['content']['initial_cash'],'1000')
        self.assertEqual(record['snapshot']['options']['execution_delay_bars'],0)
        self.assertTrue(record['data_id'].startswith('sha256:'))
        self.assertTrue(record['code_id'].startswith('sha256:'))
        self.assertIn('signals.json',record['artifacts'])
        self.assertNotIn('fills',record)

    def test_study_and_child_use_final_paths_and_the_frozen_template(self):
        saved=self.publish_template(portable=True)
        output=self.study()
        records=self.command('runs','list','--definition',self.key,'--version',1)
        parents=[r for r in records if r['kind']=='validation']
        self.assertEqual(len(parents),1)
        parent=parents[0]
        self.assertEqual(parent['template_key'],saved['key'])
        self.assertEqual(parent['template_version'],1)
        from algoLibs.market_data.types import decode
        canonical=decode(json.loads((output/'validation.json').read_text()))
        projected=decode(parent['summary'])
        self.assertEqual(projected['primary'],canonical['primary'])
        self.assertEqual(projected['folds'][0]['metrics'],canonical['folds'][0]['metrics'])
        self.assertNotIn('path',projected['folds'][0])
        self.assertNotIn('daily',projected['folds'][0])
        self.assertNotIn('oos_segments',projected)
        children=self.command('runs','list','--parent-id',parent['run_id'])
        self.assertEqual(len(children),1)
        child=children[0]
        self.assertEqual(child['artifact_uri'],str((output/'cases/fold-001/run').resolve()))
        self.assertEqual(child['publication_status'],'published')
        self.assertEqual(child['execution_status'],'succeeded')
        self.assertEqual(child['summary'],json.loads((output/'cases/fold-001/run/report.json').read_text()))
        self.assertEqual(child['template_key'],saved['key'])
        self.assertFalse('.validation-' in child['artifact_uri'])

    def test_failed_publication_keeps_completed_execution_and_retains_staged_artifacts(self):
        self.publish()
        output=self.root/'run';preview=self.root/'preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        rename=Path.rename
        def deny_publication(path,target):
            if path.name.startswith('.spot-run-'):
                raise OSError('Injected publication filesystem failure')
            return rename(path,target)
        with patch.object(Path,'rename',deny_publication),self.assertRaisesRegex(OSError,'filesystem failure'):
            self.command('momentum','--definition',self.key,'--definition-version',1,
                         '--resolved-definition',preview/'resolved-definition.json','--output',output)
        rows=self.command('runs','list','--definition',self.key,'--version',1)
        self.assertEqual(len(rows),1)
        record=rows[0]
        self.assertEqual(record['execution_status'],'succeeded')
        self.assertEqual(record['publication_status'],'failed')
        retained=Path(record['retained_uri'])
        self.assertTrue((retained/'result.json').is_file())
        self.assertTrue((retained/'manifest.json').is_file())
        self.assertFalse(output.exists())

    def test_comparison_registers_success_and_failure_children_without_a_new_result_engine(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from test_robustness import plan
        declared=plan();declared['cases']=[dict(id='baseline'),dict(id='invalid',fee_multiplier='100000'),
            dict(id='invalid-horizon',excluded_horizons=[[999,1999]])]
        self.plan_path.write_text(json.dumps(declared))
        output=self.root/'comparison'
        self.command('compare','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,
                     '--cases',self.plan_path,'--output',output)
        records=self.command('runs','list')
        parents=[r for r in records if r['artifact_uri']==str(output.resolve())]
        self.assertEqual(len(parents),1)
        parent=parents[0]
        self.assertEqual(parent['execution_status'],'failed')
        self.assertEqual(parent['publication_status'],'published')
        self.assertEqual(parent['summary'],json.loads((output/'comparison.json').read_text()))
        children=self.command('runs','list','--parent-id',parent['run_id'])
        self.assertEqual(len(children),3)
        self.assertEqual(sorted(r['execution_status'] for r in children),['failed','failed','succeeded'])
        failed=next(r for r in children if r['execution_status']=='failed')
        self.assertEqual(failed['publication_status'],'failed')
        self.assertIsNotNone(failed['error'])
        for child in children:
            if child['execution_status']=='failed':
                self.assertTrue((Path(child['retained_uri'])/'failure.json').is_file(),child['retained_uri'])

    def test_capacity_indexes_the_existing_report_and_both_accounts(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        liquidity=self.root/'liquidity'
        self.command('qualify-liquidity','--input',self.root,'--snapshot',self.prices,
                     '--availability-lag-seconds',2,'--output',liquidity)
        declared=dict(schema='momentum-capacity-v1',name='Registry control',hypothesis='Technical check',
            policy=dict(max_participation='.1',impact_coefficient_bps='0',max_age_seconds=7200),
            cases=[dict(id='baseline',initial_cash='1000',constrained=False),
                   dict(id='constrained',initial_cash='2000',constrained=True)])
        self.plan_path.write_text(json.dumps(declared));output=self.root/'capacity'
        self.command('capacity','--snapshot',self.prices,'--liquidity',liquidity,'--spec',self.spec,
                     '--recipe',self.recipe,'--plan',self.plan_path,'--output',output)
        parents=[r for r in self.command('runs','list') if r['artifact_uri']==str(output.resolve())]
        self.assertEqual(len(parents),1)
        parent=parents[0]
        self.assertEqual(parent['summary'],json.loads((output/'comparison.json').read_text()))
        self.assertEqual(parent['publication_status'],'published')
        children=self.command('runs','list','--parent-id',parent['run_id'])
        self.assertEqual(len(children),2)
        self.assertTrue(all(r['publication_status']=='published' for r in children))

    def test_failed_study_execution_stays_failed_when_its_export_also_fails(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from test_robustness import plan
        declared=plan();declared['cases']=[dict(id='baseline'),dict(id='invalid',fee_multiplier='100000')]
        self.plan_path.write_text(json.dumps(declared));output=self.root/'double-failure'
        rename=Path.rename
        def deny_parent(path,target):
            if path.name.startswith('.related-runs-'):raise OSError('Injected export failure')
            return rename(path,target)
        with patch.object(Path,'rename',deny_parent),self.assertRaises(OSError):
            self.command('compare','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,
                         '--cases',self.plan_path,'--output',output)
        parent=next(r for r in self.command('runs','list') if r['artifact_uri']==str(output.resolve()))
        self.assertEqual(parent['execution_status'],'failed')
        self.assertEqual(parent['publication_status'],'failed')

    def test_interrupted_parent_indexing_recovers_failure_receipt_locations_after_rename(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from test_robustness import plan
        from algoFarmBT.backtests.execute_momentum_backtest import main
        declared=plan();declared['cases']=[dict(id='baseline'),dict(id='invalid',fee_multiplier='100000')]
        self.plan_path.write_text(json.dumps(declared));output=self.root/'interrupted-study'
        rename=Path.rename;pending={}
        def capture_before_publish(path,target):
            if path.name.startswith('.related-runs-'):
                for receipt in (self.root/'.backtest-runs').glob('*.json'):
                    if not receipt.name.endswith(('.snapshot.json','.publication.json')):
                        raw=receipt.read_bytes();pending[receipt]=raw
                        record=json.loads(raw)['record']
                        if record['kind']=='robustness':
                            self.assertEqual(record['retained_uri'],str(path.resolve()))
            return rename(path,target)
        with patch.dict(os.environ,{'postgres_url':''}),patch.object(Path,'rename',capture_before_publish),contextlib.redirect_stdout(io.StringIO()):
            main(['compare','--snapshot',str(self.prices),'--spec',str(self.spec),'--recipe',str(self.recipe),
                  '--cases',str(self.plan_path),'--output',str(output)])
        self.assertEqual(len(pending),3)
        for receipt,raw in pending.items():receipt.write_bytes(raw)
        parent_receipt=next(p for p,raw in pending.items() if json.loads(raw)['record']['kind']=='robustness')
        parent=self.command('runs','reconcile','--receipt',parent_receipt)['record']
        self.assertEqual(parent['publication_status'],'published')
        children=self.command('runs','list','--parent-id',parent['run_id'])
        failed=next(r for r in children if r['execution_status']=='failed')
        self.assertTrue((Path(failed['retained_uri'])/'failure.json').is_file(),failed['retained_uri'])

    def test_portable_replay_is_indexed_at_the_final_destination(self):
        self.publish_template(portable=True)
        original=self.study();output=self.root/'replay'
        self.command('validate','--replay',original,'--output',output)
        parents=[r for r in self.command('runs','list') if r['artifact_uri']==str(output.resolve())]
        self.assertEqual(len(parents),1)
        parent=parents[0]
        self.assertEqual(parent['kind'],'replay')
        self.assertEqual(parent['template_key'],self.template_key)
        self.assertEqual(parent['publication_status'],'published')
        self.assertEqual(parent['manifest_sha256'],(output/'manifest.sha256').read_text().strip())
        children=self.command('runs','list','--parent-id',parent['run_id'])
        self.assertEqual(len(children),1)
        self.assertEqual(children[0]['artifact_uri'],str((output/'cases/fold-001/run').resolve()))
        self.assertTrue(Path(children[0]['retained_uri']).is_dir())
        self.assertEqual(children[0]['publication_status'],'published')

    def test_quote_caller_indexes_its_canonical_report_after_sealing_exports(self):
        self.command('definitions','migrate')
        source=self.quote_source();output=self.root/'quote'
        from algoFarmBT.backtests.execute_moving_average_backtest import main
        from test_spot_inputs import T,H
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            backtest=main(['--start',T.isoformat(),'--end',(T+9*H).isoformat(),'--symbols','TEST',
                           '--output',str(output)],data_source=source)
        parents=[r for r in self.command('runs','list') if r['artifact_uri']==str(output.resolve())]
        self.assertEqual(len(parents),1)
        record=parents[0]
        self.assertEqual(record['kind'],'quote')
        self.assertEqual(record['publication_status'],'published')
        self.assertEqual(record['summary'],json.loads((output/'report.json').read_text()))
        from algoLibs.market_data.types import decode
        self.assertEqual(decode(record['summary']),backtest.performance_report())
        self.assertTrue(record['data_id'].startswith('sha256:'))
        self.assertEqual(record['snapshot']['options']['quote_settings']['broker_parameters']['delivery_min'],'2')
        self.assertEqual(record['snapshot']['options']['quote_settings']['dataset'],source.dataset)
        self.assertTrue((output/'report.xlsx').is_file())

    def test_quote_without_export_is_registered_as_unpublished_execution(self):
        from datetime import timedelta
        from uuid import uuid4
        self.command('definitions','migrate');source=self.quote_source()
        before={r['run_id'] for r in self.command('runs','list','--limit',1000)}
        from algoFarmBT.backtests.execute_moving_average_backtest import main
        from test_spot_inputs import T,H
        end=(T+9*H+timedelta(microseconds=uuid4().int%999999+1)).isoformat()
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            backtest=main(['--start',T.isoformat(),'--end',end,'--symbols','TEST'],data_source=source)
        rows=[r for r in self.command('runs','list','--limit',1000) if r['run_id'] not in before
              and r['kind']=='quote' and r['snapshot']['options']['quote_settings']['end']==end]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['execution_status'],'succeeded')
        self.assertEqual(rows[0]['publication_status'],'pending')
        self.assertIsNone(rows[0]['artifact_uri'])
        self.assertIsNone(rows[0]['manifest_sha256'])
        from algoLibs.market_data.types import decode
        self.assertEqual(decode(rows[0]['summary']),backtest.performance_report())

    def test_empty_quote_window_keeps_the_existing_unexported_caller_contract(self):
        from datetime import timedelta
        from uuid import uuid4
        self.command('definitions','migrate');source=self.quote_source()
        before={r['run_id'] for r in self.command('runs','list','--limit',1000)}
        from algoFarmBT.backtests.execute_moving_average_backtest import main
        from test_spot_inputs import T,H
        end=(T+11*H+timedelta(microseconds=uuid4().int%999999+1)).isoformat()
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),contextlib.redirect_stdout(io.StringIO()):
            backtest=main(['--start',(T+10*H).isoformat(),'--end',end,'--symbols','TEST'],data_source=source)
        self.assertTrue(backtest.portfolio.portfolio_data.empty)
        rows=[r for r in self.command('runs','list','--limit',1000) if r['run_id'] not in before
              and r['kind']=='quote' and r['snapshot']['options']['quote_settings']['end']==end]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['execution_status'],'succeeded')
        self.assertEqual(rows[0]['publication_status'],'pending')
        self.assertIsNone(rows[0]['summary'])

    def test_file_run_freezes_resolved_defaults_and_supported_settings(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        recipe=json.loads(self.recipe.read_text());recipe.pop('rv_fast_span',None)
        self.recipe.write_text(json.dumps(recipe));output=self.root/'defaults'
        self.command('momentum','--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,
                     '--duckdb',self.path,'--output',output)
        record=next(r for r in self.command('runs','list') if r['artifact_uri']==str(output.resolve()))
        self.assertEqual(record['snapshot']['resolved']['recipe']['rv_fast_span'],72)
        self.assertEqual(record['snapshot']['resolved']['spec']['initial_cash'],'1000')
        self.assertEqual(record['snapshot']['resolved']['spec']['data_id'],record['data_id'])
        self.assertEqual(record['snapshot']['options']['market_access'],'repository_query_visitor')

    def test_interrupted_indexing_requires_a_complete_seal_and_keeps_the_snapshot_unchanged(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from algoFarmBT.backtests.execute_momentum_backtest import main
        for name,sealed in [('sealed',True),('partial',False)]:
            with self.subTest(sealed=sealed):
                output=self.root/name
                with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
                    main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),
                          '--recipe',str(self.recipe),'--output',str(output)])
                receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json')
                             if not p.name.endswith(('.snapshot.json','.publication.json')) and json.loads(p.read_text())['record']['artifact_uri']==str(output.resolve()))
                journal=json.loads(receipt.read_text());record=journal['record']
                snapshot=Path(record['snapshot_uri']);before=(snapshot.read_bytes(),snapshot.stat().st_mtime_ns)
                record.update(execution_status='running',publication_status='pending',revision=0,
                              finished_at=None,summary=None,artifacts={},manifest_sha256=None)
                receipt.write_text(json.dumps(journal))
                if not sealed:(output/'manifest.sha256').unlink()
                recovered=self.command('runs','reconcile','--receipt',receipt)['record']
                self.assertEqual(recovered['publication_status'],'published' if sealed else 'pending')
                self.assertEqual(recovered['execution_status'],'succeeded' if sealed else 'running')
                self.assertEqual(before,(snapshot.read_bytes(),snapshot.stat().st_mtime_ns))
                self.assertEqual(self.command('runs','show','--id',record['run_id']),recovered)

    def test_recovery_rejects_a_resealed_output_with_a_different_frozen_data_identity(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from algoFarmBT.backtests.execute_momentum_backtest import main,_json
        from algoLibs.market_data.types import decode
        from algoFarmBT.spot_inputs import digest
        output=self.root/'mismatched'
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),'--recipe',str(self.recipe),'--output',str(output)])
        receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json')))
        journal=json.loads(receipt.read_text());record=journal['record']
        record.update(execution_status='running',publication_status='pending',revision=0,
                      finished_at=None,summary=None,artifacts={},manifest_sha256=None)
        receipt.write_text(json.dumps(journal))
        manifest=decode(json.loads((output/'manifest.json').read_text()))
        manifest['data_id']='sha256:'+'0'*64
        (output/'manifest.json').write_text(_json(manifest))
        (output/'manifest.sha256').write_text(digest(output/'manifest.json')+'\n')
        with self.assertRaisesRegex(ValueError,'data identity'):
            self.command('runs','reconcile','--receipt',receipt)
        with self.assertRaises(LookupError):self.command('runs','show','--id',record['run_id'])

    def test_recovery_rejects_a_resealed_recipe_that_disagrees_with_the_frozen_settings(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from algoFarmBT.backtests.execute_momentum_backtest import main,_json
        from algoLibs.market_data.types import decode
        from algoFarmBT.spot_inputs import digest
        output=self.root/'changed-recipe'
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),'--recipe',str(self.recipe),'--output',str(output)])
        receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json')))
        journal=json.loads(receipt.read_text());record=journal['record']
        record.update(execution_status='running',publication_status='pending',revision=0,
                      finished_at=None,summary=None,artifacts={},manifest_sha256=None)
        receipt.write_text(json.dumps(journal))
        recipe=json.loads((output/'recipe.json').read_text());recipe['vol_target']='0.99'
        (output/'recipe.json').write_text(json.dumps(recipe))
        manifest=decode(json.loads((output/'manifest.json').read_text()))
        manifest['files']['recipe.json']=digest(output/'recipe.json')
        (output/'manifest.json').write_text(_json(manifest))
        (output/'manifest.sha256').write_text(digest(output/'manifest.json')+'\n')
        with self.assertRaisesRegex(ValueError,'frozen input'):
            self.command('runs','reconcile','--receipt',receipt)

    def test_recovery_cannot_register_another_identity_against_a_sealed_account(self):
        from uuid import uuid4
        self.inputs();self.database.close();self.command('definitions','migrate')
        from algoFarmBT.backtests.execute_momentum_backtest import main
        output=self.root/'identity'
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),'--recipe',str(self.recipe),'--output',str(output)])
        receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json')))
        journal=json.loads(receipt.read_text());record=journal['record']
        record.update(run_id=uuid4().hex,execution_status='running',publication_status='pending',revision=0,
                      finished_at=None,summary=None,artifacts={},manifest_sha256=None)
        alias=receipt.with_name(record['run_id']+'.json');alias.write_text(json.dumps(journal))
        with self.assertRaisesRegex(ValueError,'run identity'):
            self.command('runs','reconcile','--receipt',alias)

    def test_query_filters_and_repeated_repository_finalization_preserve_the_immutable_snapshot(self):
        from copy import deepcopy
        from algoLibs.dao.data_repository import DataRepository
        from algoLibs.dao.sql_alchemy.sql_alchemy_client_manager import SqlAlchemyClientManager
        from algoLibs.data_objects.backtest_run_object import BacktestRunObject
        from algoLibs.data_objects.repository_info import RepositoryInfo
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        self.ordinary()
        rows=self.command('runs','list','--definition',self.key,'--version',1)
        record=rows[0]
        self.assertEqual(self.command('runs','list','--definition',self.key,'--version',2),[])
        self.assertEqual(self.command('runs','list','--definition',self.key,'--status','failed'),[])
        self.assertEqual(self.command('runs','list','--definition',self.key,'--started-before',record['started_at']),[])
        self.assertEqual(self.command('runs','list','--definition',self.key,'--started-after',record['started_at']),rows)
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        manager=SqlAlchemyClientManager(URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname']))
        repo=DataRepository(sql_alchemy_client_manager=manager)
        try:
            self.assertEqual(repo.save(BacktestRunObject(record),RepositoryInfo(cache_domain=False)),record)
            changed=deepcopy(record);changed['snapshot']['inputs']['config']['content']['initial_cash']='999'
            changed['revision']+=1
            with self.assertRaisesRegex(ValueError,'immutable snapshot'):
                repo.save(BacktestRunObject(changed),RepositoryInfo(cache_domain=False))
            changed=deepcopy(record);changed['summary']={'net_pnl':'made-up'};changed['revision']+=1
            with self.assertRaisesRegex(ValueError,'finalization conflicts'):
                repo.save(BacktestRunObject(changed),RepositoryInfo(cache_domain=False))
        finally:manager.engine.dispose()
        self.assertEqual(self.command('runs','show','--id',record['run_id']),record)

    def test_new_catalog_profile_version_cannot_rewrite_an_old_run_or_its_offline_configuration(self):
        from test_execution_profiles import ProfileTests,cost_profile
        profile=ProfileTests.publish_profile(self)
        definition=ProfileTests.publish_definition(self,dict(execution_cost=profile))
        preview=self.root/'preview';output=self.root/'old-profile'
        self.command('momentum','--definition',definition['key'],'--definition-version',1,'--dry-run','--output',preview)
        self.command('momentum','--definition',definition['key'],'--definition-version',1,
                     '--resolved-definition',preview/'resolved-definition.json','--output',output)
        record=self.command('runs','list','--definition',definition['key'],'--version',1)[0]
        frozen=Path(record['snapshot_uri']).read_bytes()
        config=cost_profile();config['periods'][0]['parameters']['fee_rate']='0.002'
        ProfileTests.publish_profile(self,config,key=profile['key'],version=2)
        self.assertEqual(self.command('runs','show','--id',record['run_id']),record)
        self.assertEqual(Path(record['snapshot_uri']).read_bytes(),frozen)
        pinned=record['snapshot']['attachments']['definition.json']['content']['configuration']['profiles']['execution_cost']
        self.assertEqual(pinned,profile)
        from algoFarmBT.backtests.execute_momentum_backtest import main
        offline_preview=self.root/'offline-preview';offline=self.root/'offline'
        with patch.dict(os.environ,{'postgres_url':''}),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--definition-file',str(output/'definition.json'),'--dry-run','--output',str(offline_preview)])
            main(['momentum','--definition-file',str(output/'definition.json'),
                  '--resolved-definition',str(offline_preview/'resolved-definition.json'),'--output',str(offline)])
        for name in ('result.json','targets.json','report.json','signals.json'):
            self.assertEqual((output/name).read_bytes(),(offline/name).read_bytes())

    def test_concurrent_repeat_finalization_keeps_one_valid_recovery_receipt(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from algoFarmBT.backtests.execute_momentum_backtest import main
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        self.ordinary()
        record=self.command('runs','list','--definition',self.key,'--version',1)[0]
        receipt=Path(record['snapshot_uri']).with_name(record['run_id']+'.json')
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        barrier=Barrier(2);replace=Path.replace
        def simultaneous(path,target):
            if Path(target)==receipt and path.suffix=='.tmp':barrier.wait(timeout=10)
            return replace(path,target)
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),patch.object(Path,'replace',simultaneous),contextlib.redirect_stdout(io.StringIO()):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures=[pool.submit(main,['runs','reconcile','--receipt',str(receipt)]) for _ in range(2)]
                for future in futures:future.result(timeout=30)
        self.assertEqual(json.loads(receipt.read_text())['record'],record)
        self.assertEqual(self.command('runs','show','--id',record['run_id']),record)

    def test_reconciliation_recovers_a_commit_before_the_receipt_write(self):
        self.inputs();self.database.close();self.command('definitions','migrate')
        from algoFarmBT.backtests.execute_momentum_backtest import main
        output=self.root/'commit-window';pending={};rename=Path.rename
        def retain_pending(path,target):
            if path.name.startswith('.spot-run-'):
                for receipt in (self.root/'.backtest-runs').glob('*.json'):
                    if not receipt.name.endswith(('.snapshot.json','.publication.json')):
                        pending[receipt]=receipt.read_bytes()
            return rename(path,target)
        with patch.dict(os.environ,{'postgres_url':''}),patch.object(Path,'rename',retain_pending),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),
                  '--recipe',str(self.recipe),'--output',str(output)])
        self.assertEqual(len(pending),1)
        receipt,raw=next(iter(pending.items()));receipt.write_bytes(raw)
        record=json.loads(raw)['record'];self.assertIsNone(record['finished_at'])
        replace=Path.replace
        def deny_receipt(path,target):
            if Path(target).resolve()==receipt.resolve():raise OSError('Injected receipt publication interruption')
            return replace(path,target)
        with patch.object(Path,'replace',deny_receipt),self.assertRaisesRegex(OSError,'receipt publication interruption'):
            self.command('runs','reconcile','--receipt',receipt)
        stored=self.command('runs','show','--id',record['run_id'])
        self.assertEqual(stored['publication_status'],'published')
        self.assertEqual(receipt.read_bytes(),raw)
        first=self.command('runs','reconcile','--receipt',receipt)
        second=self.command('runs','reconcile','--receipt',receipt)
        self.assertEqual(first['index_status'],'indexed')
        self.assertEqual(first,second)
        self.assertEqual(first['record'],stored)

    def test_concurrent_first_reconciliation_adopts_one_committed_completion(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        from algoFarmBT.backtests.execute_momentum_backtest import main
        self.inputs();self.database.close();self.command('definitions','migrate')
        output=self.root/'first-completion';pending={};rename=Path.rename
        def retain_pending(path,target):
            if path.name.startswith('.spot-run-'):
                for receipt in (self.root/'.backtest-runs').glob('*.json'):
                    if not receipt.name.endswith(('.snapshot.json','.publication.json')):
                        pending[receipt]=receipt.read_bytes()
            return rename(path,target)
        with patch.dict(os.environ,{'postgres_url':''}),patch.object(Path,'rename',retain_pending),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),
                  '--recipe',str(self.recipe),'--output',str(output)])
        receipt,raw=next(iter(pending.items()));receipt.write_bytes(raw)
        record=json.loads(raw)['record'];self.assertIsNone(record['finished_at'])
        db=conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        url=URL.create('postgresql+psycopg',username=db['user'],host=db['host'],port=int(db['port']),database=db['dbname'])
        barrier=Barrier(2);read_text=Path.read_text
        def read_pending_together(path,*args,**kwargs):
            value=read_text(path,*args,**kwargs)
            if path.resolve()==receipt.resolve():barrier.wait(timeout=10)
            return value
        with patch.dict(os.environ,{'postgres_url':url.render_as_string(hide_password=False)}),patch.object(Path,'read_text',read_pending_together),contextlib.redirect_stdout(io.StringIO()):
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures=[pool.submit(main,['runs','reconcile','--receipt',str(receipt)]) for _ in range(2)]
                for future in futures:future.result(timeout=30)
        journal=json.loads(receipt.read_text())
        self.assertEqual(journal['index_status'],'indexed')
        self.assertEqual(journal['record']['publication_status'],'published')
        self.assertEqual(journal['record'],self.command('runs','show','--id',record['run_id']))

    def test_database_outage_can_be_reconciled_twice_without_rerunning_or_changing_exports(self):
        self.publish()
        from algoFarmBT.backtests.execute_momentum_backtest import main
        output=self.root/'outage'
        with patch.dict(os.environ,{'postgres_url':'postgresql+psycopg://clawdbot@127.0.0.1:1/algofarm_migration_test?connect_timeout=1'}),contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),
                  '--recipe',str(self.recipe),'--output',str(output)])
        receipt=next(p for p in (self.root/'.backtest-runs').glob('*.json') if not p.name.endswith(('.snapshot.json','.publication.json')))
        journal=json.loads(receipt.read_text())
        self.assertEqual(journal['index_status'],'pending')
        self.assertEqual(journal['record']['execution_status'],'succeeded')
        self.assertEqual(journal['record']['publication_status'],'published')
        before={str(p.relative_to(output)):p.read_bytes() for p in output.rglob('*') if p.is_file()}
        self.recipe.unlink();self.spec.unlink()
        first=self.command('runs','reconcile','--receipt',receipt)
        second=self.command('runs','reconcile','--receipt',receipt)
        self.assertEqual(first,second)
        self.assertEqual(first['index_status'],'indexed')
        shown=self.command('runs','show','--id',journal['record']['run_id'])
        self.assertEqual(shown,journal['record'])
        self.assertEqual(before,{str(p.relative_to(output)):p.read_bytes() for p in output.rglob('*') if p.is_file()})

    def test_child_stays_pending_and_retained_when_parent_publication_fails(self):
        self.publish_template()
        preview=self.root/'preview';output=self.root/'failed-study'
        self.command('validate','--template',self.template_key,'--template-version',1,'--dry-run','--output',preview)
        rename=Path.rename
        observed=[]
        def deny_parent(path,target):
            if path.name.startswith('.validation-'):
                rows=self.command('runs','list','--definition',self.key,'--version',1)
                observed.extend(r for r in rows if r['parent_id'] is not None)
                raise OSError('Injected parent publication failure')
            return rename(path,target)
        with patch.object(Path,'rename',deny_parent),self.assertRaisesRegex(OSError,'parent publication'):
            self.command('validate','--template',self.template_key,'--template-version',1,
                         '--resolved-plan',preview/'resolved-plan.json','--output',output)
        self.assertEqual(len(observed),1)
        self.assertEqual(observed[0]['publication_status'],'pending_parent')
        rows=self.command('runs','list','--definition',self.key,'--version',1)
        parent=next(r for r in rows if r['parent_id'] is None)
        child=next(r for r in rows if r['parent_id'] is not None)
        self.assertEqual(parent['execution_status'],'succeeded')
        self.assertEqual(parent['publication_status'],'failed')
        self.assertTrue((Path(child['retained_uri'])/'report.json').is_file())
        receipt=self.root/'.backtest-runs'/(parent['run_id']+'.json')
        recovered=self.command('runs','reconcile','--receipt',receipt)
        self.assertEqual(recovered['record']['publication_status'],'failed')
        self.assertEqual(self.command('runs','show','--id',child['run_id'])['publication_status'],'pending_parent')
        self.assertFalse(output.exists())
