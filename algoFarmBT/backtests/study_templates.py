"""Typed saved inputs for the existing validation runner; no study execution loop."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import tempfile

from algoLibs.dao.query.backtest_definition_query import BacktestDefinitionQuery
from algoLibs.data_objects.backtest_definition_object import BacktestDefinitionObject
from algoLibs.data_objects.repository_info import RepositoryInfo
from .definitions import canonical, repository, resolve_configuration, definition_source, storage_context


def fields(value,names):
    if not isinstance(value,dict) or set(value)!=set(names.split()):
        raise ValueError('Explicit supported template fields required: '+names)


def configuration_files(configuration,plan,directory,auxiliary_raw=None):
    paths={key:Path(directory)/(key+'.json') for key in ('spec','recipe','plan')}
    for key,value in [('spec',configuration['spec']),('recipe',configuration['recipe']),('plan',plan)]:
        paths[key].write_text(canonical(value))
    if auxiliary_raw is not None:
        paths['auxiliary']=Path(directory)/'auxiliary.json';paths['auxiliary'].write_bytes(auxiliary_raw)
    return paths


def bind_plan(plan,configuration):
    if not isinstance(plan,dict) or plan.get('schema') not in ('chronological-validation-v2','chronological-validation-v3'):
        raise ValueError('Saved study templates require v2/v3; v1 retains its direct explicit-fold contract')
    if configuration['recipe'] is None:raise ValueError('Study templates require a recipe; explicit targets support ordinary frozen replay')
    plan=deepcopy(plan)
    plan['recipe_sha256']=hashlib.sha256(canonical(configuration['recipe']).encode()).hexdigest()
    return plan


def data_contract(source,configuration):
    if configuration['spec'].get('schema')=='funded-options-v1':
        return dict(dataset='live.quote',interval_seconds=configuration['spec']['interval_seconds'],data_id=source.data_id,availability_policy='available_option_quotes_v1',universe=[dict(symbol=c.symbol,instrument_id=c.instrument_id,venue_id=c.venue_id) for c in sorted(source.spec.contracts,key=lambda c:c.symbol)])
    identities={(s['symbol'],s['instrument_id'],s['venue_id']) for s in source.manifest['sources']}
    return dict(dataset='public.md_bar',interval_seconds=configuration['spec']['interval_seconds'],
        data_id=source.data_id,availability_policy=source.availability_policy,
        universe=[dict(symbol=s,instrument_id=i,venue_id=v) for s,i,v in sorted(identities)])


def validate_template(envelope):
    fields(envelope,'key version name schema_version workflow_kind configuration source_documents content_sha256')
    body=dict(envelope);sha=body.pop('content_sha256')
    if hashlib.sha256(canonical(body).encode()).hexdigest()!=sha:
        raise ValueError('Template content checksum differs')
    if (envelope['schema_version']!='study-template-v1' or envelope['workflow_kind']!='chronological_validation'
            or not isinstance(envelope['key'],str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}',envelope['key'])
            or type(envelope['version']) is not int or envelope['version']<1
            or not isinstance(envelope['name'],str) or not envelope['name'].strip()):
        raise ValueError('Supported template schema/workflow, safe key, explicit version and name required')
    config=envelope['configuration'];fields(config,'definition plan portable data_contract')
    definition=config['definition'];configuration=resolve_configuration(definition)
    if configuration['recipe'] is None:raise ValueError('Study templates require a recipe; explicit targets support ordinary frozen replay')
    if type(config['portable']) is not bool:
        raise ValueError('Explicit template portability required')
    if configuration['inputs']['market']['kind'] not in ('duckdb','duckdb_parquet','native_snapshot'):
        raise ValueError('Study templates require a qualified native repository source')
    documents=envelope['source_documents'];fields(documents,'plan.json')
    if not isinstance(documents['plan.json'],str):raise ValueError('Original plan text required')
    original=json.loads(documents['plan.json'])
    allowed={hashlib.sha256(definition['source_documents']['recipe.json'].encode()).hexdigest(),
             hashlib.sha256(canonical(configuration['recipe']).encode()).hexdigest()}
    if original.get('recipe_sha256') not in allowed:
        raise ValueError('Plan recipe identity differs from the selected definition')
    if canonical(bind_plan(original,configuration))!=canonical(config['plan']):
        raise ValueError('Original plan differs from resolved template plan')
    contract=config['data_contract'];fields(contract,'dataset interval_seconds data_id availability_policy universe')
    option=configuration['spec'].get('schema')=='funded-options-v1'
    if (contract['dataset']!=('live.quote' if option else 'public.md_bar') or contract['interval_seconds']!=(configuration['spec']['interval_seconds'] if option else 3600)
            or contract['data_id']!=configuration['inputs']['snapshot']['data_id']):
        raise ValueError('Qualified hourly template data contract required')
    return envelope


def resolve_template_values(envelope,overrides=None):
    validate_template(envelope)
    if overrides is None:overrides={}
    if not isinstance(overrides,dict) or set(overrides)-{'recipe','spec','options','plan','portable'}:
        raise ValueError('Supported explicit template overrides required')
    config=envelope['configuration']
    configuration=resolve_configuration(config['definition'],{k:v for k,v in overrides.items() if k in ('recipe','spec','options')})
    plan=deepcopy(config['plan'])
    changes=overrides.get('plan',{})
    if not isinstance(changes,dict) or set(changes)-set(plan):
        raise ValueError('Unknown template plan override')
    plan.update(changes);plan=bind_plan(plan,configuration)
    portable=overrides.get('portable',config['portable'])
    if type(portable) is not bool:raise ValueError('Boolean portable setting required')
    return configuration,plan,portable


def template_identity(envelope,overrides):
    definition=envelope['configuration']['definition']
    return dict(key=envelope['key'],version=envelope['version'],sha256=envelope['content_sha256'],
                definition_key=definition['key'],definition_version=definition['version'],overrides=overrides)


def template_report_context(envelope,configuration,overrides):
    """One source for frozen research/profile attribution and physical provenance."""
    context=dict(configuration['options'].get('report_context',{}))
    context['study_template']=template_identity(envelope,overrides)
    context['storage_input']=storage_context(configuration['inputs']['market'])
    if configuration.get('profiles'):
        context['profiles']=configuration['profiles']
        if configuration['spec'].get('schema')!='funded-options-v1' and {'allocation','account'} & set(configuration['profiles']):
            from .profiles import allocation_account_details
            context['allocation_account']=allocation_account_details(configuration)
    return context


def validate_execution_receipt(receipt,source,raw_config,raw_recipe,raw_plan,raw_auxiliary,options,folds):
    """Bind exported configuration to actual runner inputs, including offline replay."""
    fields(receipt,'schema template configuration plan overrides portable data_contract')
    if receipt['schema']!='resolved-study-template-v1':raise ValueError('Unsupported resolved template schema')
    config,plan,portable=resolve_template_values(receipt['template'],receipt['overrides'])
    expected=dict(schema=receipt['schema'],template=receipt['template'],configuration=config,plan=plan,
                  overrides=receipt['overrides'],portable=portable,data_contract=receipt['template']['configuration']['data_contract'])
    if canonical(expected)!=canonical(receipt) or data_contract(source,config)!=receipt['data_contract']:
        raise ValueError('Resolved template or qualified source contract differs')
    if (options['report_context'] or {}).get('study_template')!=template_identity(receipt['template'],receipt['overrides']):
        raise ValueError('Study template attribution differs from the immutable receipt')
    expected_context=template_report_context(receipt['template'],config,receipt['overrides'])
    actual_context=dict(options['report_context'])
    # Offline replay changes only physical storage provenance. All declared
    # labels, profile identities and account evidence remain immutable.
    expected_context.pop('storage_input',None);actual_context.pop('storage_input',None)
    if canonical(expected_context)!=canonical(actual_context):
        raise ValueError('Study report context differs from the immutable template receipt')
    if any(raw!=canonical(value).encode() for raw,value in
           ((raw_config,config['spec']),(raw_recipe,config['recipe']),(raw_plan,plan))):
        raise ValueError('Actual study inputs differ from resolved template')
    for key in ('execution_delay_bars','retain_trace','fixed_reference_weights','liquidity_policy'):
        expected=config['options'].get(key,False if key=='retain_trace' else 0 if key=='execution_delay_bars' else None)
        if canonical(options[key])!=canonical(expected):
            raise ValueError('Executed study option differs from resolved template: '+key)
    if bool(options.get('portable'))!=portable:
        raise ValueError('Portable execution differs from resolved template')
    aux=config['inputs']['auxiliary']
    if (hashlib.sha256(raw_auxiliary).hexdigest() if raw_auxiliary is not None else None)!=(aux['sha256'] if aux else None):
        raise ValueError('Actual auxiliary input differs from resolved template')
    liq=config['inputs']['liquidity']
    if options['liquidity_data_id']!=(liq['data_id'] if liq else None):
        raise ValueError('Actual liquidity input differs from resolved template')
    if config.get('profiles'):
        from .profiles import select_period
        starts=[f['test_start'] for f in folds]
        if plan['selection_rule']=='training_rank':starts += [f['development_start'] for f in folds]
        from algoLibs.market_data.types import utc
        start=min(map(utc,starts));end=max(utc(f['test_end']) for f in folds)
        for profile in config['profiles'].values():
            actual=select_period(profile,start,end)
            pinned=select_period(profile,config['spec']['start'],config['spec']['end'])
            if canonical(actual)!=canonical(pinned):
                raise ValueError('Study rule period differs from frozen definition; time-varying rules are unsupported')


def run_template(envelope,destination,*,dry_run=False,resolved_plan=None,overrides=None):
    configuration,plan,portable=resolve_template_values(envelope,overrides)
    overrides={} if overrides is None else overrides
    config=envelope['configuration']
    with definition_source(configuration) as prepared, tempfile.TemporaryDirectory(prefix='study-inputs-') as temporary:
        source=prepared['source']
        if data_contract(source,configuration)!=config['data_contract']:
            raise ValueError('Template qualified data/universe/availability contract changed')
        paths=configuration_files(configuration,plan,temporary,prepared['auxiliary_raw'])
        options=configuration['options']
        context=template_report_context(envelope,configuration,overrides)
        receipt=dict(schema='resolved-study-template-v1',template=envelope,configuration=configuration,
                     plan=plan,overrides=overrides,portable=portable,data_contract=config['data_contract'])
        from .validation import run_validation
        return run_validation(configuration['inputs']['snapshot']['path'],paths['spec'],paths['recipe'],paths['plan'],destination,
            auxiliary_path=paths.get('auxiliary'),data_repository=prepared['repository'],dry_run=dry_run,
            resolved_plan_path=resolved_plan,portable=portable,
            liquidity_path=configuration['inputs']['liquidity']['path'] if configuration['inputs']['liquidity'] else None,
            liquidity_policy=options.get('liquidity_policy'),execution_delay_bars=options.get('execution_delay_bars',0),
            retain_trace=options.get('retain_trace',False),fixed_reference_weights=options.get('fixed_reference_weights'),report_context=context,
            template_receipt=receipt)


def command(args):
    repo=repository()
    try:
        if args.template_action=='show':
            return validate_template(repo.query(BacktestDefinitionQuery(args.key,args.version)))
        definition=repo.query(BacktestDefinitionQuery(args.definition,args.definition_version))
        configuration=resolve_configuration(definition)
        text=Path(args.plan).read_bytes().decode('utf-8');plan=json.loads(text)
        with definition_source(configuration) as prepared:
            contract=data_contract(prepared['source'],configuration)
        envelope=dict(key=args.key,version=args.version,name=args.name,schema_version='study-template-v1',
            workflow_kind='chronological_validation',configuration=dict(definition=definition,
                plan=bind_plan(plan,configuration),portable=args.portable,data_contract=contract),source_documents={'plan.json':text})
        envelope['content_sha256']=hashlib.sha256(canonical(envelope).encode()).hexdigest()
        validate_template(envelope)
        with tempfile.TemporaryDirectory(prefix='template-preflight-') as temporary:
            run_template(envelope,Path(temporary)/'preview',dry_run=True)
        return repo.save(BacktestDefinitionObject(envelope),RepositoryInfo(cache_domain=False))
    finally:
        repo.sql_alchemy_client_manager.engine.dispose()


def add_commands(actions):
    choices=actions.add_parser('templates',help='Publish/read immutable chronological study templates').add_subparsers(
        dest='template_action',required=True)
    publish=choices.add_parser('publish');show=choices.add_parser('show')
    for parser in (publish,show):
        parser.add_argument('--key',required=True);parser.add_argument('--version',type=int,required=True)
    for key in ('name','definition','plan'):publish.add_argument('--'+key,required=True)
    publish.add_argument('--definition-version',type=int,required=True)
    publish.add_argument('--portable',action='store_true')


def run_saved(args):
    if any(getattr(args,k) is not None for k in ('snapshot','spec','recipe','plan','duckdb','parquet','auxiliary',
            'liquidity','liquidity_policy','report_config','execution_delay_bars')) or args.trace or args.portable or args.replay:
        raise ValueError('Template selection cannot be mixed with file/replay options; use explicit overrides')
    if args.template_file:
        if args.template_version is not None:raise ValueError('An exported template already declares its version')
        envelope=json.loads(Path(args.template_file).read_text())
    else:
        repo=repository()
        try:envelope=repo.query(BacktestDefinitionQuery(args.template,args.template_version))
        finally:repo.sql_alchemy_client_manager.engine.dispose()
    overrides=json.loads(Path(args.overrides).read_text()) if args.overrides else {}
    return run_template(envelope,args.output,dry_run=args.dry_run,resolved_plan=args.resolved_plan,overrides=overrides)
