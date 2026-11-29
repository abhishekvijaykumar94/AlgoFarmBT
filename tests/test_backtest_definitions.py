"""Saved definitions through the public command and an isolated PostgreSQL DB."""
import contextlib
from copy import deepcopy
import hashlib
import io
import json
import os
import shutil
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from algoFarmBT.backtests.execute_momentum_backtest import main
from algoLibs.market_data.types import decode
import test_walk_forward as fixture


@unittest.skipUnless(os.environ.get('ALGOFARM_TEST_POSTGRES_URL'),
                     'Requires isolated ALGOFARM_TEST_POSTGRES_URL')
class DefinitionTests(unittest.TestCase):
    setUp = fixture.WalkForwardTests.setUp
    inputs = fixture.WalkForwardTests.inputs

    def command(self, *args):
        from psycopg.conninfo import conninfo_to_dict
        config = conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        if config.get('dbname') != 'algofarm_migration_test' or config.get('host') not in ('127.0.0.1', 'localhost'):
            raise ValueError('Definitions require the isolated local migration database')
        from sqlalchemy import URL
        url = URL.create('postgresql+psycopg', username=config.get('user'),
                         password=config.get('password'), host=config['host'],
                         port=int(config.get('port', 5432)), database=config['dbname'])
        with patch.dict(os.environ, {'postgres_url':url.render_as_string(hide_password=False)}):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                main(list(map(str, args)))
        return json.loads(output.getvalue())

    def publish(self, *options, execution_profile=None, recipe_changes=None):
        self.inputs(end=537)
        if execution_profile is not None:
            spec = json.loads(self.spec.read_text());spec['execution_profile'] = execution_profile
            self.spec.write_text(json.dumps(spec))
        if recipe_changes:
            recipe = json.loads(self.recipe.read_text());recipe.update(recipe_changes)
            self.recipe.write_text(json.dumps(recipe))
        self.database.close()
        self.key = 'fixture-' + uuid4().hex
        self.command('definitions','migrate')
        return self.command('definitions','publish','--key',self.key,'--version',1,
                            '--name','Known momentum fixture','--snapshot',self.prices,
                            '--spec',self.spec,'--recipe',self.recipe,'--duckdb',self.path,*options)

    def test_published_definition_can_be_retrieved_with_resolved_defaults(self):
        published = self.publish()
        actual = self.command('definitions','show','--key',self.key,'--version',1)
        self.assertEqual(actual, published)
        self.assertEqual(actual['key'], self.key)
        self.assertEqual(actual['version'], 1)
        self.assertEqual(actual['configuration']['recipe']['vol_target'], '0.50')
        self.assertEqual(actual['configuration']['recipe']['horizons'][0], [4,16,'0.05'])
        self.assertEqual(actual['configuration']['spec']['initial_cash'], '1000')
        self.assertEqual(actual['source_documents']['recipe.json'], self.recipe.read_text())

    def test_saved_definition_preview_and_execution_match_the_existing_file_run(self):
        self.publish()
        preview = self.root/'preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--dry-run','--output',preview)
        frozen = preview/'resolved-definition.json'
        self.assertTrue(frozen.is_file())
        self.assertFalse((preview/'result.json').exists())
        actual = self.root/'saved-run'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--resolved-definition',frozen,'--output',actual)
        original = self.root/'file-run'
        with contextlib.redirect_stdout(io.StringIO()):
            main(['momentum','--snapshot',str(self.prices),'--spec',str(self.spec),
                  '--recipe',str(self.recipe),'--duckdb',str(self.path),'--output',str(original)])
        for name in ('result.json','targets.json','report.json','signals.json'):
            self.assertEqual(decode(json.loads((actual/name).read_text())),
                             decode(json.loads((original/name).read_text())), name)
        audit = decode(json.loads((actual/'data-access.json').read_text()))
        self.assertEqual(audit['route'], 'DataRepository.query -> DataRequest.accept -> backend visitor')
        self.assertTrue(audit['reads'])
        self.assertTrue((actual/'definition.json').is_file())
        self.assertTrue((actual/'resolved-definition.json').is_file())
        self.assertTrue((actual/'report.xlsx').is_file())

    def test_exported_definition_rejects_changed_content_before_preview(self):
        exported = self.publish()
        exported['configuration']['recipe']['vol_target'] = '0.99'
        path = self.root/'exported.json'
        path.write_text(json.dumps(exported))
        preview = self.root/'invalid-preview'
        with self.assertRaisesRegex(ValueError, 'checksum'):
            self.command('momentum','--definition-file',path,'--dry-run','--output',preview)
        self.assertFalse(preview.exists())

    def test_unknown_contracts_and_unresolved_settings_are_rejected_even_with_a_valid_hash(self):
        original = self.publish()
        changes = [
            lambda d: d.update(schema_version='future-version'),
            lambda d: d.update(workflow_kind='arbitrary-python-strategy'),
            lambda d: d['configuration'].update(unknown_setting=True),
            lambda d: d['configuration']['options'].update(retain_trace='false'),
            lambda d: d['configuration']['recipe'].pop('horizons'),
            lambda d: d['configuration']['inputs']['market'].update(kind='fallback_reader'),
            lambda d: d['source_documents'].update({'recipe.json':'{}'}),
        ]
        for number, change in enumerate(changes):
            with self.subTest(number=number):
                body = deepcopy(original)
                change(body)
                body.pop('content_sha256')
                body['content_sha256'] = hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()
                path = self.root/'invalid.json';path.write_text(json.dumps(body))
                with self.assertRaises(ValueError):
                    self.command('momentum','--definition-file',path,'--dry-run','--output',self.root/str(number))

    def test_explicit_overrides_are_frozen_without_changing_the_saved_version(self):
        original = self.publish()
        overrides = self.root/'overrides.json'
        overrides.write_text(json.dumps({'recipe':{'vol_target':'0.25'},'spec':{'initial_cash':'2000'}}))
        preview = self.root/'override-preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--overrides',overrides,'--dry-run','--output',preview)
        frozen = json.loads((preview/'resolved-definition.json').read_text())
        self.assertEqual(frozen['configuration']['recipe']['vol_target'], '0.25')
        self.assertEqual(frozen['configuration']['spec']['initial_cash'], '2000')
        self.assertEqual(frozen['overrides'], json.loads(overrides.read_text()))
        self.assertEqual(self.command('definitions','show','--key',self.key,'--version',1), original)
        overrides.write_text(json.dumps({'recipe':{'vol_target':'0.75'}}))
        destination = self.root/'changed-overrides'
        with self.assertRaisesRegex(ValueError, 'Frozen definition'):
            self.command('momentum','--definition',self.key,'--definition-version',1,
                         '--overrides',overrides,'--resolved-definition',preview/'resolved-definition.json','--output',destination)
        self.assertFalse(destination.exists())

    def test_existing_report_diagnostics_and_delay_are_part_of_the_saved_definition(self):
        report = self.root/'report-options.json'
        weights = {symbol:'0.1' for symbol in ('BTCUSDT','ETHUSDT','SOLUSDT')}
        report.write_text(json.dumps({'fixed_reference_weights':weights}))
        saved = self.publish('--trace','--execution-delay-bars',1,'--report-config',report)
        self.assertTrue(saved['configuration']['options']['retain_trace'])
        self.assertEqual(saved['configuration']['options']['fixed_reference_weights'], weights)
        preview = self.root/'report-preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--dry-run','--output',preview)
        actual = self.root/'report-run'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--resolved-definition',preview/'resolved-definition.json','--output',actual)
        self.assertTrue((actual/'calculation-trace.jsonl').is_file())
        self.assertTrue((actual/'execution-trace.jsonl').is_file())
        from algoFarmBT.backtests.execute_momentum_backtest import run_momentum
        original = self.root/'report-file-run'
        run_momentum(self.prices,self.spec,self.recipe,original,retain_trace=True,
                     execution_delay_bars=1,fixed_reference_weights=weights)
        for name in ('result.json','targets.json','benchmarks.json'):
            self.assertEqual(decode(json.loads((actual/name).read_text())),
                             decode(json.loads((original/name).read_text())),name)

    def test_sealed_run_configuration_executes_without_postgres_or_original_config_files(self):
        self.publish()
        preview, actual, offline = (self.root/name for name in ('preview','actual','offline'))
        self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--resolved-definition',preview/'resolved-definition.json','--output',actual)
        self.spec.unlink(); self.recipe.unlink(); shutil.rmtree(preview)
        with patch.dict(os.environ, {'postgres_url':'postgresql+psycopg://invalid@127.0.0.1:1/unavailable?connect_timeout=1'}):
            with contextlib.redirect_stdout(io.StringIO()):
                main(['momentum','--definition-file',str(actual/'definition.json'),
                      '--resolved-definition',str(actual/'resolved-definition.json'),'--output',str(offline)])
        for name in ('result.json','targets.json','report.json','signals.json'):
            self.assertEqual(decode(json.loads((actual/name).read_text())),
                             decode(json.loads((offline/name).read_text())),name)
        manifest = decode(json.loads((offline/'manifest.json').read_text()))
        for name, checksum in manifest['files'].items():
            self.assertEqual(hashlib.sha256((offline/name).read_bytes()).hexdigest(),checksum,name)

    def test_optional_qualified_liquidity_is_pinned_and_reused_by_the_existing_runner(self):
        self.inputs()
        from algoFarmBT.liquidity_inputs import qualify_liquidity
        liquidity = self.root/'liquidity'
        qualify_liquidity(self.root,self.prices,liquidity,availability_lag_seconds=2)
        policy = self.root/'policy.json'
        policy.write_text(json.dumps(dict(max_participation='0.1',impact_coefficient_bps='0',max_age_seconds=7200)))
        saved = self.publish('--liquidity',liquidity,'--liquidity-policy',policy,
                             execution_profile='research_lagged_volume_v1')
        self.assertEqual(saved['configuration']['inputs']['liquidity']['path'],str(liquidity.resolve()))
        self.assertEqual(saved['configuration']['options']['liquidity_policy']['max_participation'],'0.1')
        preview = self.root/'liquidity-preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        actual = self.root/'liquidity-run'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--resolved-definition',preview/'resolved-definition.json','--output',actual)
        from algoFarmBT.backtests.execute_momentum_backtest import run_momentum
        original = self.root/'liquidity-original'
        run_momentum(self.prices,self.spec,self.recipe,original,liquidity_path=liquidity,
                     liquidity_policy=json.loads(policy.read_text()))
        self.assertEqual(decode(json.loads((actual/'result.json').read_text())),
                         decode(json.loads((original/'result.json').read_text())))

    def test_supplied_risk_inputs_are_pinned_and_drive_the_existing_signal(self):
        from test_spot_inputs import T
        auxiliary = self.root/'auxiliary.json'
        auxiliary.write_text(json.dumps([dict(symbol=symbol,field='regime',observed_at=T.isoformat(),
            available_at=T.isoformat(),value='0',units='dimensionless',source_id='fixture-regime')
            for symbol in ('BTCUSDT','ETHUSDT','SOLUSDT')]))
        saved = self.publish('--auxiliary',auxiliary,recipe_changes=dict(regime_mode='supplied_multiplier',
            auxiliary_rules=[dict(field='regime',source_id='fixture-regime',max_age_seconds=9999999)]))
        self.assertEqual(saved['configuration']['inputs']['auxiliary']['sha256'],
                         hashlib.sha256(auxiliary.read_bytes()).hexdigest())
        preview = self.root/'aux-preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        actual = self.root/'aux-run'
        self.command('momentum','--definition',self.key,'--definition-version',1,
                     '--resolved-definition',preview/'resolved-definition.json','--output',actual)
        result = decode(json.loads((actual/'result.json').read_text()))
        self.assertEqual(result['fills'], [])
        self.assertEqual(result['final_cash'], 1000)
        self.assertEqual((actual/'auxiliary.json').read_bytes(),auxiliary.read_bytes())
        auxiliary.write_text('[]')
        with self.assertRaisesRegex(ValueError,'auxiliary'):
            self.command('momentum','--definition',self.key,'--definition-version',1,
                         '--resolved-definition',preview/'resolved-definition.json','--output',self.root/'stale-aux')

    def test_repository_publication_is_atomic_idempotent_and_database_versions_are_immutable(self):
        original = self.publish()
        from concurrent.futures import ThreadPoolExecutor
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL, text
        from sqlalchemy.exc import DBAPIError
        from algoLibs.dao import DataRepository
        from algoLibs.dao.sql_alchemy.sql_alchemy_client_manager import SqlAlchemyClientManager
        from algoLibs.dao.sql_alchemy_models.backtest_definition_model import BacktestDefinitionRecord as Record
        from algoLibs.dao.query.backtest_definition_query import BacktestDefinitionQuery
        from algoLibs.data_objects.backtest_definition_object import BacktestDefinitionObject
        from algoLibs.data_objects.repository_info import RepositoryInfo
        config = conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        manager = SqlAlchemyClientManager(URL.create('postgresql+psycopg',username=config['user'],
            host=config['host'],port=int(config['port']),database=config['dbname']))
        self.addCleanup(manager.engine.dispose)
        repository = DataRepository(sql_alchemy_client_manager=manager)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: repository.save(BacktestDefinitionObject(original),
                                RepositoryInfo(cache_domain=False)),range(4)))
        self.assertEqual(results,[original]*4)
        changed = dict(original,name='Conflicting name')
        with self.assertRaisesRegex(ValueError,'different content'):
            repository.save(BacktestDefinitionObject(changed),RepositoryInfo(cache_domain=False))
        for operation in ('update','delete','truncate'):
            with self.subTest(operation=operation), self.assertRaisesRegex(DBAPIError,'immutable'):
                if operation=='update':
                    manager.update_data(Record,[Record.key==self.key],{'name':'Overwritten'})
                elif operation=='delete':
                    manager.delete_data(Record,[Record.key==self.key])
                else:
                    with manager.engine.begin() as connection:
                        connection.execute(text('TRUNCATE backtest.definition_version'))
        self.assertEqual(repository.query(BacktestDefinitionQuery(self.key,1)),original)

    def test_import_preserves_recipe_bytes_required_by_existing_plan_hashes(self):
        self.publish()
        raw = json.dumps(json.loads(self.recipe.read_text()),indent=2).replace('\n','\r\n').encode('utf-8')
        self.recipe.write_bytes(raw)
        saved = self.command('definitions','publish','--key',self.key,'--version',2,'--name','Exact import',
                            '--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,'--duckdb',self.path)
        self.assertEqual(saved['source_documents']['recipe.json'].encode('utf-8'),raw)

    def test_missing_versions_conflicting_inputs_and_unknown_overrides_never_start_a_run(self):
        self.publish()
        destination = self.root/'never-started'
        calls = [
            (LookupError, ['--definition','not-present','--definition-version',1]),
            (ValueError, ['--definition',self.key]),
            (ValueError, ['--definition',self.key,'--definition-version',1,'--spec',self.spec]),
        ]
        invalid = self.root/'unknown-overrides.json'
        invalid.write_text(json.dumps({'recipe':{'unrecognized_parameter':123}}))
        calls.append((ValueError,['--definition',self.key,'--definition-version',1,'--overrides',invalid]))
        for expected, options in calls:
            with self.subTest(options=options), self.assertRaises(expected):
                self.command('momentum',*options,'--output',destination)
            self.assertFalse(destination.exists())

    def test_native_source_change_invalidates_a_frozen_execution_before_output(self):
        self.publish()
        preview = self.root/'source-preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        from algoLibs.market_data import DuckDBDatabase
        changed = DuckDBDatabase(self.path,read_only=False)
        try:
            with changed.transaction(readonly=False) as connection:
                connection.execute('UPDATE public.md_bar SET close=999')
        finally:
            changed.close()
        destination = self.root/'changed-source'
        with self.assertRaisesRegex(ValueError,'source identity changed'):
            self.command('momentum','--definition',self.key,'--definition-version',1,
                         '--resolved-definition',preview/'resolved-definition.json','--output',destination)
        self.assertFalse(destination.exists())

    def test_denied_postgres_read_does_not_fall_back_to_file_configuration(self):
        self.publish()
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import URL
        from sqlalchemy.exc import DBAPIError
        config = conninfo_to_dict(os.environ['ALGOFARM_TEST_POSTGRES_URL'])
        role = 'af_test_definition_' + uuid4().hex
        with psycopg.connect(os.environ['ALGOFARM_TEST_POSTGRES_URL']) as connection:
            connection.execute(sql.SQL('CREATE ROLE {} LOGIN').format(sql.Identifier(role)))
        try:
            url = URL.create('postgresql+psycopg',username=role,host=config['host'],
                             port=int(config['port']),database=config['dbname'])
            destination = self.root/'denied'
            with patch.dict(os.environ, {'postgres_url':url.render_as_string(hide_password=False)}):
                with self.assertRaisesRegex(DBAPIError,'permission denied for schema backtest'):
                    main(['momentum','--definition',self.key,'--definition-version','1',
                          '--dry-run','--output',str(destination)])
            self.assertFalse(destination.exists())
        finally:
            with psycopg.connect(os.environ['ALGOFARM_TEST_POSTGRES_URL']) as connection:
                connection.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))

    def test_publishing_rejects_a_universe_that_differs_from_qualified_prices(self):
        self.publish()
        spec = json.loads(self.spec.read_text());spec['rules'] = spec['rules'][:1]
        self.spec.write_text(json.dumps(spec))
        recipe = json.loads(self.recipe.read_text())
        recipe.update(symbol_budgets={'BTCUSDT':'1'},weight_caps={'BTCUSDT':'1'})
        self.recipe.write_text(json.dumps(recipe))
        with self.assertRaisesRegex(ValueError,'qualified.*instruments'):
            self.command('definitions','publish','--key',self.key,'--version',2,'--name','Wrong universe',
                         '--snapshot',self.prices,'--spec',self.spec,'--recipe',self.recipe,'--duckdb',self.path)

    def test_a_saved_default_remains_authoritative_when_current_defaults_differ(self):
        older = self.publish()
        self.assertNotIn('vol_target',json.loads(older['source_documents']['recipe.json']))
        # A definition published when this omitted optional default was 0.25.
        older['configuration']['recipe']['vol_target'] = '0.25'
        older.pop('content_sha256')
        older['content_sha256'] = hashlib.sha256(json.dumps(older,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        exported = self.root/'older.json';exported.write_text(json.dumps(older))
        preview = self.root/'older-preview'
        self.command('momentum','--definition-file',exported,'--dry-run','--output',preview)
        frozen = json.loads((preview/'resolved-definition.json').read_text())
        self.assertEqual(frozen['configuration']['recipe']['vol_target'],'0.25')

    def test_failed_preview_export_leaves_no_partial_published_directory(self):
        self.publish()
        preview = self.root/'failed-preview'
        with patch.object(Path,'write_bytes',side_effect=OSError('disk unavailable')):
            with self.assertRaisesRegex(OSError,'disk unavailable'):
                self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        self.assertFalse(preview.exists())

    def test_effective_overrides_cannot_enable_inputs_that_are_not_supplied(self):
        self.publish()
        changes = [
            {'recipe':{'regime_mode':'supplied_multiplier','auxiliary_rules':[
                {'field':'regime','source_id':'fixture','max_age_seconds':3600}]}},
            {'options':{'liquidity_policy':{'max_participation':'0.1','impact_coefficient_bps':'0',
                                           'max_age_seconds':7200}}},
        ]
        for number, change in enumerate(changes):
            with self.subTest(number=number):
                overrides = self.root/'cross-input-overrides.json'
                overrides.write_text(json.dumps(change))
                destination = self.root/('cross-input-'+str(number))
                with self.assertRaisesRegex(ValueError,'auxiliary|Liquidity'):
                    self.command('momentum','--definition',self.key,'--definition-version',1,
                                 '--overrides',overrides,'--dry-run','--output',destination)
                self.assertFalse(destination.exists())

    def test_existing_runner_enforces_frozen_identities_at_the_consumption_handoff(self):
        self.publish()
        from algoFarmBT.backtests.execute_momentum_backtest import run_momentum
        constraints = [dict(expected_data_id='changed-data'),dict(expected_code_id='changed-code'),
                       dict(expected_liquidity_data_id='changed-liquidity')]
        for number, expected in enumerate(constraints):
            with self.subTest(expected=expected):
                destination = self.root/('handoff-'+str(number))
                with self.assertRaisesRegex(ValueError,'Frozen.*identity'):
                    run_momentum(self.prices,self.spec,self.recipe,destination,**expected)
                self.assertFalse(destination.exists())

    def test_replacement_during_execution_input_materialisation_is_rejected(self):
        self.publish()
        preview = self.root/'replacement-preview'
        self.command('momentum','--definition',self.key,'--definition-version',1,'--dry-run','--output',preview)
        # Simulate an external publisher at the filesystem boundary after preview
        # verification, while execution materializes its ordinary file inputs.
        original_write = Path.write_text
        replaced = []
        def publish_replacement(path, value, *args, **kwargs):
            if not replaced:
                from algoLibs.market_data.types import encode
                manifest = self.prices/'manifest.json'
                body = decode(json.loads(manifest.read_text()))
                body['qualification_annotation'] = 'new valid snapshot published during handoff'
                raw = json.dumps(encode(body)).encode()
                manifest.write_bytes(raw)
                (self.prices/'manifest.sha256').write_bytes(hashlib.sha256(raw).hexdigest().encode())
                replaced.append(True)
            return original_write(path,value,*args,**kwargs)
        destination = self.root/'replacement-run'
        with patch.object(Path,'write_text',new=publish_replacement):
            with self.assertRaisesRegex(ValueError,'Frozen data identity'):
                self.command('momentum','--definition',self.key,'--definition-version',1,
                             '--resolved-definition',preview/'resolved-definition.json','--output',destination)
        self.assertTrue(replaced)
        self.assertFalse(destination.exists())
