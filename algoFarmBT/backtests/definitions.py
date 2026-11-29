"""Versioned configuration for the existing momentum runner and repository route."""
from dataclasses import asdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from algoLibs.dao import DataRepository
from algoLibs.dao.query.backtest_definition_query import BacktestDefinitionQuery
from algoLibs.data_objects.backtest_definition_object import BacktestDefinitionObject
from algoLibs.data_objects.repository_info import RepositoryInfo
from algoFarmBT.spot_inputs import QualifiedSpotSource, digest
from algoFarmBT.strategies.momentum_strategy import load_recipe, resolve_recipe
from .execute_momentum_backtest import resolve_run_spec, source_snapshot


def canonical(value):
    def scalar(item):
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError('Unsupported definition value')
    return json.dumps(value, default=scalar, sort_keys=True, separators=(',', ':'), allow_nan=False)


def validate_options(options, spec):
    if not isinstance(options,dict) or set(options) != {'retain_trace','execution_delay_bars','fixed_reference_weights','report_context','liquidity_policy'}:
        raise ValueError('Explicit supported definition options required')
    if type(options['retain_trace']) is not bool or type(options['execution_delay_bars']) is not int or not 0 <= options['execution_delay_bars'] <= 168:
        raise ValueError('Supported explicit diagnostic and execution settings required')
    if not isinstance(options['report_context'],dict):
        raise ValueError('Report context must be an object')
    if options['liquidity_policy'] is not None:
        from algoLibs.backtest.liquidity import LiquidityPolicy
        LiquidityPolicy(**options['liquidity_policy'])
    if options['fixed_reference_weights'] is not None:
        from algoLibs.backtest import SpotTarget
        target = SpotTarget(spec.start, options['fixed_reference_weights'])
        if {symbol for symbol,_ in target.weights} != {r.symbol for r in spec.rules} or not 0 < sum(w for _,w in target.weights) < 1:
            raise ValueError('Fixed reference must specify every symbol and leave a cash weight')


def auxiliary_bytes(reference):
    if reference is None:
        return None
    raw = Path(reference['path']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != reference['sha256']:
        raise ValueError('Definition auxiliary identity changed')
    from algoFarmBT.strategies.momentum_strategy import AuxiliaryObservation
    values = json.loads(raw)
    if not isinstance(values,list):
        raise ValueError('Auxiliary observations must be a list')
    for row in values:
        AuxiliaryObservation(**row)
    return raw


def validate_input_requirements(recipe, inputs, options):
    if (inputs['liquidity'] is None) != (options['liquidity_policy'] is None):
        raise ValueError('Liquidity snapshot and policy are required together')
    if recipe.auxiliary_rules and inputs['auxiliary'] is None:
        raise ValueError('Enabled adjustments require an auxiliary input reference')


def validate_definition(envelope):
    def fields(value, names):
        if not isinstance(value, dict) or set(value) != set(names.split()):
            raise ValueError('Explicit supported definition fields required: '+names)
    fields(envelope, 'key version name schema_version workflow_kind configuration source_documents content_sha256')
    values = dict(envelope)
    checksum = values.pop('content_sha256', None)
    if checksum != hashlib.sha256(canonical(values).encode()).hexdigest():
        raise ValueError('Definition content checksum differs from its envelope')
    if envelope['schema_version']=='backtest-option-definition-v1':
        from .option_configuration import validate_configuration,WORKFLOW,TARGET_WORKFLOW
        target_mode=envelope['configuration']['recipe'] is None
        if envelope['workflow_kind']!=(TARGET_WORKFLOW if target_mode else WORKFLOW):raise ValueError('Unsupported option workflow')
        if not isinstance(envelope['key'],str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}',envelope['key']) or type(envelope['version']) is not int or envelope['version']<1 or not isinstance(envelope['name'],str) or not envelope['name'].strip():raise ValueError('Safe definition identity required')
        recipe,spec=validate_configuration(envelope['configuration'])
        fields(envelope['source_documents'],'targets.json spec.json' if target_mode else 'recipe.json spec.json')
        raw_spec=json.loads(envelope['source_documents']['spec.json']);raw_recipe=json.loads(envelope['source_documents']['recipe.json']) if not target_mode else None
        if target_mode and canonical(json.loads(envelope['source_documents']['targets.json']))!=canonical(envelope['configuration']['options']['targets']):raise ValueError('Original target document differs')
        if envelope['configuration']['profiles']:
            from .profiles import apply_profiles,apply_recipe_profiles
            raw_spec,_=apply_profiles(raw_spec,{},envelope['configuration']['profiles']);raw_recipe=apply_recipe_profiles(raw_recipe,raw_spec,envelope['configuration']['profiles']) if not target_mode else None
        from ..option_inputs import resolve_option_spec
        from ..strategies.iv_smile_mean_reversion import resolve_smile_recipe
        if (resolve_smile_recipe(raw_recipe) if not target_mode else None)!=recipe or resolve_option_spec(raw_spec,spec.data_id,spec.code_id)!=spec:raise ValueError('Original option documents differ from resolved definition')
        return envelope
    if envelope['schema_version'] not in ('backtest-definition-v1','backtest-definition-v2') or envelope['workflow_kind'] != 'momentum':
        raise ValueError('Unsupported definition schema or workflow')
    if (not isinstance(envelope['key'],str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}',envelope['key'])
        or type(envelope['version']) is not int or envelope['version'] < 1
        or not isinstance(envelope['name'],str) or not envelope['name'].strip()):
        raise ValueError('Safe definition key, positive version and name required')
    config = envelope['configuration']
    profiled=envelope['schema_version']=='backtest-definition-v2'
    fields(config, 'recipe spec inputs options profiles' if profiled else 'recipe spec inputs options')
    fields(config['inputs'], 'snapshot market liquidity auxiliary')
    snapshot, market = config['inputs']['snapshot'], config['inputs']['market']
    fields(snapshot, 'path data_id')
    if not isinstance(snapshot['data_id'],str) or not re.fullmatch('sha256:[0-9a-f]{64}',snapshot['data_id']):
        raise ValueError('Qualified snapshot identity required')
    if market.get('kind') == 'duckdb':
        fields(market, 'kind path sha256')
        if not isinstance(market['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',market['sha256']):
            raise ValueError('Native source checksum required')
    elif market.get('kind') == 'qualified_files':
        fields(market, 'kind')
    elif market.get('kind') == 'duckdb_parquet':
        fields(market,'kind mapping files')
        validate_registration(market['mapping'],market['files'])
    else:
        raise ValueError('Unsupported definition market source')
    for locator in (snapshot,market):
        if 'path' in locator and (not isinstance(locator['path'],str) or not Path(locator['path']).is_absolute()):
            raise ValueError('Absolute artifact locator required')
    liquidity = config['inputs']['liquidity']
    if liquidity is not None:
        fields(liquidity, 'path data_id')
        if not isinstance(liquidity['path'],str) or not Path(liquidity['path']).is_absolute():
            raise ValueError('Absolute liquidity locator required')
    auxiliary = config['inputs']['auxiliary']
    if auxiliary is not None:
        fields(auxiliary, 'path sha256')
        if (not isinstance(auxiliary['path'],str) or not Path(auxiliary['path']).is_absolute()
            or not isinstance(auxiliary['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',auxiliary['sha256'])):
            raise ValueError('Absolute auxiliary locator and checksum required')
    recipe = resolve_recipe(config['recipe'])
    if canonical(asdict(recipe)) != canonical(config['recipe']):
        raise ValueError('Definition recipe must contain every resolved default')
    spec, seconds = resolve_run_spec(config['spec'], snapshot['data_id'], 'definition-validation')
    if profiled:
        from .profiles import apply_profiles,apply_recipe_profiles
        applied_spec,applied_options=apply_profiles(config['spec'],config['options'],config['profiles'])
        applied_recipe=resolve_recipe(apply_recipe_profiles(config['recipe'],config['spec'],config['profiles']))
        if applied_recipe!=recipe or canonical(applied_spec)!=canonical(config['spec']) or canonical(applied_options)!=canonical(config['options']):
            raise ValueError('Definition differs from its resolved profile parameters')
    validate_options(config['options'], spec)
    validate_input_requirements(recipe, config['inputs'], config['options'])
    if seconds != 3600 or set(dict(recipe.symbol_budgets)) != {r.symbol for r in spec.rules}:
        raise ValueError('Hourly momentum recipe and matching run instruments required')
    documents = envelope['source_documents']
    fields(documents, 'recipe.json spec.json')
    if any(not isinstance(text,str) for text in documents.values()):
        raise ValueError('Original configuration documents must be UTF-8 text')
    original_spec=json.loads(documents['spec.json'])
    original_recipe=json.loads(documents['recipe.json'])
    if profiled:
        original_spec,_=apply_profiles(original_spec,config['options'],config['profiles'])
        original_recipe=apply_recipe_profiles(original_recipe,original_spec,config['profiles'])
    if resolve_recipe(original_recipe,pinned_defaults=config['recipe']) != recipe or resolve_run_spec(
            original_spec,snapshot['data_id'],'definition-validation')[0] != spec:
        raise ValueError('Original documents differ from resolved definition')
    return envelope


def repository():
    from algoLibs.dao.sql_alchemy.sql_alchemy_client_manager import SqlAlchemyClientManager
    if not os.environ.get('postgres_url'):
        raise ValueError('Set postgres_url to the relational PostgreSQL database')
    manager = SqlAlchemyClientManager()
    if manager.engine.url.drivername != 'postgresql+psycopg':
        manager.engine.dispose()
        raise ValueError('Definitions require a postgresql+psycopg connection')
    return DataRepository(sql_alchemy_client_manager=manager)


def migrate(repository):
    from psycopg.conninfo import make_conninfo
    from algoLibs.data_pipeline import Migration, MigrationRunner, PostgresDatabase
    url = repository.sql_alchemy_client_manager.engine.url
    parameters = dict(url.query)
    parameters.update({k:v for k,v in dict(host=url.host, port=url.port, dbname=url.database,
                                          user=url.username, password=url.password).items() if v is not None})
    database = PostgresDatabase(make_conninfo(**parameters))
    path = Path(__file__).parents[1]/'migrations/001_backtest_definitions.sql'
    return MigrationRunner(database, 'algofarm_bt.definitions').apply([
        Migration(1, 'immutable_backtest_definitions', path.read_text()),
        Migration(2, 'immutable_backtest_profiles', path.with_name('002_backtest_profiles.sql').read_text()),
        Migration(3, 'profiled_backtest_definitions', path.with_name('003_profiled_definitions.sql').read_text()),
        Migration(4, 'allocation_account_profiles', path.with_name('004_allocation_account_profiles.sql').read_text()),
        Migration(5, 'study_templates', path.with_name('005_study_templates.sql').read_text()),
        Migration(6, 'backtest_runs', path.with_name('006_backtest_runs.sql').read_text()),
        Migration(7, 'option_definitions', path.with_name('007_option_definitions.sql').read_text()),
        Migration(8, 'explicit_option_targets', path.with_name('008_option_targets.sql').read_text())])


def build_definition(args, repo=None):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}', args.key) or args.version < 1:
        raise ValueError('Explicit safe definition key and positive version required')
    if not args.name or not args.name.strip():
        raise ValueError('Definition name required')
    if json.loads(Path(args.spec).read_text()).get('schema')=='funded-options-v1':
        from .option_configuration import build
        return build(args,repo)
    if not args.recipe or getattr(args,'targets',None):raise ValueError('Momentum definitions require a recipe')
    source = QualifiedSpotSource(args.snapshot)
    raw_recipe=json.loads(Path(args.recipe).read_text())
    raw_spec = json.loads(Path(args.spec).read_text())
    profiles=None
    effective_options=dict(execution_delay_bars=args.execution_delay_bars,liquidity_policy=None)
    if args.profiles:
        from .profiles import load_references,apply_profiles,apply_recipe_profiles
        profiles=load_references(repo,args.profiles)
        if 'execution_cost' in profiles and (args.execution_delay_bars!=0 or args.liquidity_policy):
            raise ValueError('Cost profiles own delay and liquidity parameters; omit inline cost options')
        raw_spec,effective_options=apply_profiles(raw_spec,effective_options,profiles,source.manifest)
        raw_recipe=apply_recipe_profiles(raw_recipe,raw_spec,profiles)
    recipe=resolve_recipe(raw_recipe)
    spec, seconds = resolve_run_spec(raw_spec, source.data_id, 'definition-validation')
    if seconds != 3600 or set(dict(recipe.symbol_budgets)) != {r.symbol for r in spec.rules}:
        raise ValueError('Hourly momentum recipe and matching run instruments required')
    recipe.validate_availability(source.availability_policy)
    if {entry['symbol'] for entry in source.manifest['entries']} != {rule.symbol for rule in spec.rules}:
        raise ValueError('Recipe and qualified price instruments must match')
    spec_values = asdict(spec)
    for key in ('interval','data_id','code_id'):
        spec_values.pop(key)
    spec_values['interval_seconds'] = seconds
    market = dict(kind='qualified_files')
    if args.duckdb:
        market = dict(kind='duckdb', path=str(Path(args.duckdb).resolve()), sha256=digest(args.duckdb))
    if args.parquet:
        mapping=json.loads(Path(args.parquet).read_text())
        if not isinstance(mapping,dict) or any(not isinstance(v,list) or not v for v in mapping.values()):
            raise ValueError('Explicit Parquet dataset/file registrations required')
        mapping={name:[str(Path(path).resolve()) for path in paths] for name,paths in mapping.items()}
        files={p:digest(p) for paths in mapping.values() for p in paths}
        validate_registration(mapping,files)
        market=dict(kind='duckdb_parquet',mapping=mapping,files=files)
    auxiliary = dict(path=str(Path(args.auxiliary).resolve()),sha256=digest(args.auxiliary)) if args.auxiliary else None
    auxiliary_bytes(auxiliary)
    liquidity_policy=effective_options['liquidity_policy']
    if args.liquidity_policy:
        liquidity_policy=json.loads(Path(args.liquidity_policy).read_text())
    if bool(args.liquidity) != (liquidity_policy is not None):
        raise ValueError('Liquidity snapshot and policy are required together')
    liquidity = None
    if args.liquidity:
        from algoFarmBT.liquidity_inputs import load_liquidity
        liquidity = load_liquidity(args.liquidity,source,liquidity_policy)
        liquidity_policy = asdict(liquidity.policy)
    from algoLibs.backtest import Backtest
    Backtest.from_prepared(spec,source,targets=(),liquidity=liquidity,availability_policy=source.availability_policy)
    report = json.loads(Path(args.report_config).read_text()) if args.report_config else {}
    if not isinstance(report,dict) or set(report)-{'fixed_reference_weights','report_context','research_record'}:
        raise ValueError('Unknown report-config option')
    context = dict(report.get('report_context',{}))
    if 'research_record' in report:
        context['research_record'] = report['research_record']
    configuration = json.loads(canonical(dict(recipe=asdict(recipe), spec=spec_values,
        inputs=dict(snapshot=dict(path=str(Path(args.snapshot).resolve()), data_id=source.data_id), market=market,
                    liquidity=dict(path=str(Path(args.liquidity).resolve()),data_id=liquidity.data_id) if liquidity else None,
                    auxiliary=auxiliary),
        options=dict(retain_trace=args.trace, execution_delay_bars=effective_options['execution_delay_bars'],
                     fixed_reference_weights=report.get('fixed_reference_weights'),report_context=context,
                     liquidity_policy=liquidity_policy))))
    if profiles:
        configuration['profiles']=profiles
    envelope = dict(key=args.key,version=args.version,name=args.name,
                    schema_version='backtest-definition-v2' if profiles else 'backtest-definition-v1',
                    workflow_kind='momentum',configuration=configuration,
                    source_documents={'recipe.json':Path(args.recipe).read_bytes().decode('utf-8'),
                                      'spec.json':Path(args.spec).read_bytes().decode('utf-8')})
    envelope['content_sha256'] = hashlib.sha256(canonical(envelope).encode()).hexdigest()
    return validate_definition(envelope)


def command(args):
    repo = repository()
    try:
        if args.definition_action == 'migrate':
            return dict(applied=migrate(repo))
        if args.definition_action == 'publish':
            envelope = build_definition(args,repo)
            return repo.save(BacktestDefinitionObject(envelope), RepositoryInfo(cache_domain=False))
        return validate_definition(repo.query(BacktestDefinitionQuery(args.key, args.version)))
    finally:
        repo.sql_alchemy_client_manager.engine.dispose()


def add_commands(actions):
    from .study_templates import add_commands as add_template_commands
    add_template_commands(actions)
    from .profiles import add_commands as add_profile_commands
    add_profile_commands(actions)
    definitions = actions.add_parser('definitions', help='Publish/read immutable momentum definitions')
    choices = definitions.add_subparsers(dest='definition_action', required=True)
    choices.add_parser('migrate', help='Explicitly apply definition schema migrations')
    publish = choices.add_parser('publish')
    show = choices.add_parser('show')
    for parser in (publish,show):
        parser.add_argument('--key', required=True)
        parser.add_argument('--version', type=int, required=True)
    for name in ('name','snapshot','spec'):
        publish.add_argument('--'+name, required=True)
    strategy=publish.add_mutually_exclusive_group(required=True)
    strategy.add_argument('--recipe');strategy.add_argument('--targets')
    registration=publish.add_mutually_exclusive_group()
    registration.add_argument('--duckdb')
    registration.add_argument('--parquet',help='Registered local datasets and explicit file lists; frozen at publication')
    publish.add_argument('--report-config')
    publish.add_argument('--trace',action='store_true')
    publish.add_argument('--execution-delay-bars',type=int,default=0)
    publish.add_argument('--liquidity')
    publish.add_argument('--liquidity-policy')
    publish.add_argument('--auxiliary')
    publish.add_argument('--profiles',help='JSON mapping of profile kinds to explicit key/version references')


def resolve_configuration(envelope, overrides=None):
    """Resolve supported explicit overrides for ordinary runs and study templates."""
    validate_definition(envelope)
    configuration = deepcopy(envelope['configuration'])
    overrides = {} if overrides is None else overrides
    if not isinstance(overrides,dict) or set(overrides)-{'recipe','spec','options'}:
        raise ValueError('Override sections must be recipe, spec or options')
    for section, values in overrides.items():
        if not isinstance(values,dict) or not isinstance(configuration[section],dict) or set(values)-set(configuration[section]):
            raise ValueError('Unknown or malformed definition overrides')
        configuration[section].update(values)
    if envelope['schema_version']=='backtest-option-definition-v1':
        from .option_configuration import validate_configuration
        validate_configuration(configuration)
        return configuration
    if 'profiles' in configuration:
        from .profiles import apply_profiles,apply_recipe_profiles
        resolved_spec,resolved_options=apply_profiles(configuration['spec'],configuration['options'],configuration['profiles'])
        resolved_recipe=resolve_recipe(apply_recipe_profiles(configuration['recipe'],configuration['spec'],configuration['profiles']))
        if (resolved_recipe!=resolve_recipe(configuration['recipe']) or canonical(resolved_spec)!=canonical(configuration['spec'])
                or canonical(resolved_options)!=canonical(configuration['options'])):
            raise ValueError('Overrides conflict with frozen profile parameters; publish a new definition')
    recipe = resolve_recipe(configuration['recipe'])
    validate_input_requirements(recipe, configuration['inputs'], configuration['options'])
    return configuration


def validate_registration(mapping,files):
    from algoLibs.market_data.catalog import dataset
    if not isinstance(mapping,dict) or 'public.md_bar' not in mapping or not isinstance(files,dict):
        raise ValueError('Explicit qualified bar Parquet registration required')
    for name,paths in mapping.items():
        dataset(name)
        if not isinstance(paths,list) or not paths or len(set(paths))!=len(paths):
            raise ValueError('Explicit unique Parquet file lists required')
        if any(not isinstance(p,str) or not Path(p).is_absolute() for p in paths):
            raise ValueError('Absolute concrete Parquet locators required')
    if set(files)!={p for paths in mapping.values() for p in paths} or any(
            not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}',sha) for sha in files.values()):
        raise ValueError('Exact Parquet file identities required')


def storage_context(market):
    if market['kind']=='duckdb':
        return dict(backend='duckdb',path=market['path'],sha256=market['sha256'],read_only=True)
    if market['kind']=='duckdb_parquet':
        return dict(backend='duckdb_parquet',mapping=market['mapping'],files=market['files'],read_only=True)
    return None


@contextmanager
def definition_source(configuration):
    """Open and verify one qualified source through the shared repository route."""
    inputs = configuration['inputs']
    if configuration['spec'].get('schema')=='funded-options-v1':
        from .option_configuration import source as option_source
        source,data_repository,spec,recipe=option_source(configuration,source_snapshot()[0])
        yield dict(source=source,repository=data_repository,spec=spec,recipe=recipe,liquidity=None,auxiliary_raw=None)
        return
    recipe = resolve_recipe(configuration['recipe'])
    validate_input_requirements(recipe, inputs, configuration['options'])
    auxiliary_raw = auxiliary_bytes(inputs['auxiliary'])
    client = None
    data_repository = None
    try:
        market = inputs['market']
        if market['kind'] == 'duckdb':
            if digest(market['path']) != market['sha256']:
                raise ValueError('Definition market source identity changed')
            from algoLibs.market_data import DuckDBClientManager
            client = DuckDBClientManager(path=market['path'])
            data_repository = DataRepository(market_data_client_manager=client)
        elif market['kind']=='duckdb_parquet':
            if any(digest(path)!=sha for path,sha in market['files'].items()):
                raise ValueError('Definition market source identity changed')
            from algoLibs.market_data import DuckDBClientManager
            client=DuckDBClientManager(path=':memory:',parquet_sources=market['mapping'])
            data_repository=DataRepository(market_data_client_manager=client)
        source = QualifiedSpotSource(inputs['snapshot']['path'], repository=data_repository)
        if source.data_id != inputs['snapshot']['data_id']:
            raise ValueError('Definition qualified data identity changed')
        if 'profiles' in configuration:
            from .profiles import apply_profiles
            apply_profiles(configuration['spec'],configuration['options'],configuration['profiles'],source.manifest)
        spec, _ = resolve_run_spec(configuration['spec'], source.data_id, source_snapshot()[0])
        validate_options(configuration['options'], spec)
        if set(dict(recipe.symbol_budgets)) != {r.symbol for r in spec.rules}:
            raise ValueError('Recipe symbols must match run instruments')
        if {entry['symbol'] for entry in source.manifest['entries']} != {rule.symbol for rule in spec.rules}:
            raise ValueError('Recipe and qualified price instruments must match')
        recipe.validate_availability(source.availability_policy)
        liquidity = None
        if inputs['liquidity'] is not None:
            from algoFarmBT.liquidity_inputs import load_liquidity
            liquidity = load_liquidity(inputs['liquidity']['path'],source,configuration['options']['liquidity_policy'])
            if liquidity.data_id != inputs['liquidity']['data_id']:
                raise ValueError('Definition liquidity identity changed')
        from algoLibs.backtest import Backtest
        Backtest.from_prepared(spec,source,targets=(),execution_delay_bars=configuration['options']['execution_delay_bars'],
                              liquidity=liquidity,availability_policy=source.availability_policy)
        yield dict(source=source, repository=data_repository, spec=spec, recipe=recipe,
                   liquidity=liquidity, auxiliary_raw=auxiliary_raw)
    finally:
        if client is not None:
            client.close()


def run_saved(args):
    """Resolve once, then delegate to the ordinary runner; no financial loop here."""
    if any(getattr(args, name,None) is not None for name in
           ('snapshot','spec','recipe','duckdb','auxiliary','liquidity','liquidity_policy','report_config','targets')) or getattr(args,'trace',False):
        raise ValueError('Saved definitions cannot be mixed with file configuration flags')
    if args.definition_file:
        if args.definition_version is not None:
            raise ValueError('An exported definition already declares its version')
        envelope = json.loads(Path(args.definition_file).read_text())
    else:
        repo = repository()
        try:
            envelope = repo.query(BacktestDefinitionQuery(args.definition, args.definition_version))
        finally:
            repo.sql_alchemy_client_manager.engine.dispose()
    overrides = json.loads(Path(args.overrides).read_text()) if args.overrides else {}
    configuration = resolve_configuration(envelope, overrides)
    inputs = configuration['inputs']
    with definition_source(configuration) as prepared:
        source, data_repository = prepared['source'], prepared['repository']
        spec, recipe, auxiliary_raw = prepared['spec'], prepared['recipe'], prepared['auxiliary_raw']
        market = inputs['market']
        option=configuration['spec'].get('schema')=='funded-options-v1'
        history_start=spec.start if option else source.history_start(spec.start,recipe.warmup_bars)
        observed=len(source.events) if option else sum(len(batch) for batch in QualifiedSpotSource(source.directory,repository=data_repository,bounds=(history_start,spec.end)))
        frozen = dict(schema='resolved-backtest-definition-v1', definition=envelope,
                      configuration=configuration, overrides=overrides, data_id=source.data_id, code_id=spec.code_id,
                      source_manifest=source.read_audit if option else source.manifest, availability_policy='available_quote' if option else source.availability_policy,
                      coverage=dict(start=history_start,end=spec.end,bars=observed))
        if option:
            from algoLibs.calculators.vectorized_greek_calculator import pricing_environment
            frozen['pricing_environment']=pricing_environment() if recipe is not None or spec.hedge_policy is not None else None
        if not option and {'allocation','account'} & set(configuration.get('profiles',{})):
            from .profiles import allocation_account_details
            frozen['allocation_account']=allocation_account_details(configuration)
        frozen_bytes = canonical(frozen).encode()
        if args.dry_run:
            if args.resolved_definition is not None:
                raise ValueError('Preview does not accept a previous resolved definition')
            destination = Path(args.output)
            if destination.exists():
                raise FileExistsError(destination)
            destination.parent.mkdir(parents=True,exist_ok=True)
            stage = Path(tempfile.mkdtemp(prefix='.definition-preview-',dir=destination.parent))
            try:
                (stage/'resolved-definition.json').write_bytes(frozen_bytes)
                (stage/'resolved-definition.sha256').write_text(hashlib.sha256(frozen_bytes).hexdigest()+'\n')
                (stage/'definition.json').write_text(canonical(envelope))
                stage.rename(destination)
            except BaseException:
                shutil.rmtree(stage,ignore_errors=True)
                raise
            return dict(status='preview',key=envelope['key'],version=envelope['version'],data_id=source.data_id,
                        resolved_definition=str(destination/'resolved-definition.json'))
        if args.resolved_definition is None:
            raise ValueError('Saved-definition execution requires a frozen --resolved-definition preview')
        pinned = Path(args.resolved_definition)
        if digest(pinned) != pinned.with_suffix('.sha256').read_text().strip() or pinned.read_bytes() != frozen_bytes:
            raise ValueError('Frozen definition or inputs changed; preview again explicitly')
        from .execute_momentum_backtest import run_momentum
        with tempfile.TemporaryDirectory(prefix='backtest-definition-') as directory:
            spec_path, recipe_path = Path(directory)/'spec.json', Path(directory)/'recipe.json'
            spec_path.write_text(canonical(configuration['spec']))
            recipe_path.write_text(canonical(configuration['recipe']))
            auxiliary_path = None
            if auxiliary_raw is not None:
                auxiliary_path = Path(directory)/'auxiliary.json'
                auxiliary_path.write_bytes(auxiliary_raw)
            if option:
                from .execute_options import run_options
                targets_path=None
                if recipe is None:
                    targets_path=Path(directory)/'targets.json';targets_path.write_text(canonical(configuration['options']['targets']))
                return run_options(spec_path,targets_path,args.output,data_repository=data_repository,recipe_path=recipe_path if recipe is not None else None,native_snapshot_path=inputs['snapshot']['path'],expected_data_id=frozen['data_id'],expected_code_id=frozen['code_id'],expected_native_manifest_sha256=inputs['market']['manifest_sha256'],expected_pricing_environment=frozen['pricing_environment'],report_context=dict(definition=dict(key=envelope['key'],version=envelope['version'],sha256=envelope['content_sha256']),profiles=configuration['profiles']),additional_attachments={'definition.json':canonical(envelope).encode(),'resolved-definition.json':frozen_bytes,'resolved-definition.sha256':hashlib.sha256(frozen_bytes).hexdigest().encode()+b'\n'})
            context = dict(configuration['options']['report_context'])
            context['definition'] = dict(key=envelope['key'],version=envelope['version'],sha256=envelope['content_sha256'])
            if 'profiles' in configuration:
                context['profiles']=configuration['profiles']
            if 'allocation_account' in frozen:
                context['allocation_account']=frozen['allocation_account']
            if storage_context(market) is not None:
                context['storage_input'] = storage_context(market)
            result = run_momentum(source.directory,spec_path,recipe_path,args.output,
                auxiliary_path=auxiliary_path,
                expected_data_id=frozen['data_id'],expected_code_id=frozen['code_id'],
                expected_liquidity_data_id=inputs['liquidity']['data_id'] if inputs['liquidity'] else None,
                data_repository=data_repository,report_context=context,
                retain_trace=configuration['options']['retain_trace'],
                fixed_reference_weights=configuration['options']['fixed_reference_weights'],
                liquidity_path=inputs['liquidity']['path'] if inputs['liquidity'] else None,
                liquidity_policy=configuration['options']['liquidity_policy'],
                execution_delay_bars=configuration['options']['execution_delay_bars'],
                additional_attachments={'definition.json':canonical(envelope).encode(),
                                        'resolved-definition.json':frozen_bytes,
                                        'resolved-definition.sha256':hashlib.sha256(frozen_bytes).hexdigest().encode()+b'\n'})
        return dict(status='succeeded',key=envelope['key'],version=envelope['version'],
                    fills=len(result.fills),final_cash=str(result.final_cash),
                    equity=str(result.equity[-1].equity),total_fees=str(result.total_fees))
