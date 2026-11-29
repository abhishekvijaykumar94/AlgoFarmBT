"""Option configuration adapter; persistence remains in definitions/profiles."""
from dataclasses import asdict
from pathlib import Path
import hashlib
import json
from algoLibs.market_data.snapshots import SnapshotReader
from ..option_inputs import QualifiedOptionSource,resolve_option_spec
from ..strategies.iv_smile_mean_reversion import resolve_smile_recipe,IVSmileMeanReversionStrategy

SCHEMA='backtest-option-definition-v1'
WORKFLOW='iv_smile_mean_reversion'
TARGET_WORKFLOW='option_targets'

def validate_configuration(config):
    from .definitions import canonical
    from .profiles import fields
    fields(config,'recipe spec inputs options profiles')
    fields(config['inputs'],'snapshot market liquidity auxiliary')
    fields(config['inputs']['snapshot'],'path data_id')
    fields(config['inputs']['market'],'kind manifest_sha256')
    if config['inputs']['market']['kind']!='native_snapshot' or config['inputs']['liquidity'] is not None or config['inputs']['auxiliary'] is not None:raise ValueError('Explicit native option inputs and supported options required')
    if not Path(config['inputs']['snapshot']['path']).is_absolute():raise ValueError('Absolute option snapshot required')
    import re
    if not re.fullmatch('sha256:[0-9a-f]{64}',config['inputs']['snapshot']['data_id']) or not re.fullmatch('[0-9a-f]{64}',config['inputs']['market']['manifest_sha256']):raise ValueError('Qualified option identities required')
    spec=resolve_option_spec(config['spec'],config['inputs']['snapshot']['data_id'],'definition-validation')
    recipe=None
    if config['recipe'] is None:
        fields(config['options'],'targets')
        from algoLibs.backtest.option_types import ContractTarget,validate_contract_targets
        if not isinstance(config['options']['targets'],list):raise ValueError('Explicit target list required')
        validate_contract_targets([ContractTarget(**r) for r in config['options']['targets']],spec)
    else:
        if config['options']!={}:raise ValueError('Unsupported smile options')
        recipe=resolve_smile_recipe(config['recipe']);IVSmileMeanReversionStrategy(recipe,spec)
        if canonical(asdict(recipe))!=canonical(config['recipe']):raise ValueError('Explicit resolved smile recipe required')
    if not isinstance(config['profiles'],dict):raise ValueError('Explicit profile mapping required')
    if config['profiles']:
        from .profiles import apply_profiles,apply_recipe_profiles
        effective,options=apply_profiles(config['spec'],config['options'],config['profiles'])
        applied=apply_recipe_profiles(config['recipe'],effective,config['profiles']) if recipe is not None else None
        if recipe is None and 'allocation' in config['profiles']:raise ValueError('Explicit targets do not use a smile allocation profile')
        if canonical(effective)!=canonical(config['spec']) or canonical(options)!=canonical(config['options']) or canonical(applied)!=canonical(config['recipe']):raise ValueError('Overrides conflict with frozen option profiles')
    return recipe,spec

def source(configuration,code_id):
    from ..spot_inputs import digest
    inputs=configuration['inputs'];path=Path(inputs['snapshot']['path'])
    if digest(path/'manifest.json')!=inputs['market']['manifest_sha256']:raise ValueError('Definition native snapshot changed')
    snapshot=SnapshotReader(path)
    spec=resolve_option_spec(configuration['spec'],inputs['snapshot']['data_id'],code_id)
    prepared=QualifiedOptionSource(snapshot.repository,spec)
    if prepared.data_id!=inputs['snapshot']['data_id']:raise ValueError('Definition qualified option identity changed')
    return prepared,snapshot.repository,spec,resolve_smile_recipe(configuration['recipe']) if configuration['recipe'] is not None else None

def build(args,repo):
    from .definitions import canonical
    from ..spot_inputs import digest
    if any(getattr(args,k,None) for k in ('duckdb','parquet','auxiliary','liquidity','liquidity_policy','report_config','trace','execution_delay_bars')):raise ValueError('Option definitions use a frozen native snapshot and recipe timing')
    raw_spec=json.loads(Path(args.spec).read_text());raw_recipe=json.loads(Path(args.recipe).read_text()) if args.recipe else None;profiles={}
    if bool(args.recipe)==bool(getattr(args,'targets',None)):raise ValueError('Options require exactly one recipe or targets document')
    if args.profiles:
        from .profiles import load_references,apply_profiles,apply_recipe_profiles
        profiles=load_references(repo,args.profiles);raw_spec,_=apply_profiles(raw_spec,{},profiles);raw_recipe=apply_recipe_profiles(raw_recipe,raw_spec,profiles) if raw_recipe is not None else None
    recipe=resolve_smile_recipe(raw_recipe) if raw_recipe is not None else None;spec=resolve_option_spec(raw_spec,'pending','definition-validation')
    snapshot=SnapshotReader(args.snapshot);prepared=QualifiedOptionSource(snapshot.repository,spec)
    config=json.loads(canonical(dict(recipe=asdict(recipe) if recipe is not None else None,spec=raw_spec,profiles=profiles,options={} if recipe is not None else dict(targets=json.loads(Path(args.targets).read_text())),inputs=dict(snapshot=dict(path=str(Path(args.snapshot).resolve()),data_id=prepared.data_id),market=dict(kind='native_snapshot',manifest_sha256=digest(Path(args.snapshot)/'manifest.json')),liquidity=None,auxiliary=None))))
    result=dict(key=args.key,version=args.version,name=args.name,schema_version=SCHEMA,workflow_kind=WORKFLOW if recipe is not None else TARGET_WORKFLOW,configuration=config,source_documents={'spec.json':Path(args.spec).read_text(),('recipe.json' if recipe is not None else 'targets.json'):Path(args.recipe if recipe is not None else args.targets).read_text()})
    result['content_sha256']=hashlib.sha256(canonical(result).encode()).hexdigest()
    from .definitions import validate_definition
    return validate_definition(result)


def validate_profile_parameters(kind,values,scope,model_id):
    from .profiles import fields
    from algoLibs.backtest.option_types import OptionContract
    from algoLibs.backtest.types import number,step
    if kind=='execution_cost':
        fields(values,'fee_rate fixed_fee settlement_fee slippage_bps max_quote_age_seconds')
        if any(number(values[k])<0 for k in ('fee_rate','fixed_fee','settlement_fee','slippage_bps')) or number(values['fee_rate'])>1 or number(values['slippage_bps'])>=10000 or type(values['max_quote_age_seconds']) is not int or values['max_quote_age_seconds']<0:raise ValueError('Invalid option costs')
    elif kind=='account':
        fields(values,'initial_cash cash_quantum initial_holdings desired_initial_allocations'+(' capital_policy' if model_id in ('research_option_stress_cash_account_v1','research_hedged_option_account_v1','research_package_option_account_v1') else '')+(' hedge_policy' if model_id in ('research_hedged_option_account_v1','research_package_option_account_v1') else '')+(' package_policy' if model_id=='research_package_option_account_v1' else ''))
        if model_id=='research_package_option_account_v1':
            from algoLibs.backtest.packages import PackagePolicy
            if not isinstance(values['package_policy'],dict):raise ValueError('Explicit package policy required')
            PackagePolicy(**values['package_policy'])
        if model_id in ('research_hedged_option_account_v1','research_package_option_account_v1'):
            from algoLibs.backtest.hedging import DeltaHedgePolicy
            if not isinstance(values['hedge_policy'],dict):raise ValueError('Explicit hedge policy required')
            hedge=DeltaHedgePolicy(**values['hedge_policy'])
            if any(i.venue_id!=scope['venue_id'] or i.currency!=scope['quote_currency'] for i in hedge.instruments):raise ValueError('Hedge profile scope conflicts')
        if model_id in ('research_option_stress_cash_account_v1','research_package_option_account_v1') or (model_id=='research_hedged_option_account_v1' and values['capital_policy'] is not None):
            from algoLibs.backtest.option_capital import OptionCapitalPolicy
            if not isinstance(values['capital_policy'],dict):raise ValueError('Explicit capital policy required')
            OptionCapitalPolicy(**values['capital_policy'])
        cash,quantum=number(values['initial_cash']),number(values['cash_quantum'])
        if cash<=0 or quantum<=0 or step(cash,quantum)!=cash or values['initial_holdings']!={} or values['desired_initial_allocations']!={}:raise ValueError('Funded cash-only option account required')
    elif kind=='allocation':
        fields(values,'contracts max_positions')
        if number(values['contracts'])<=0 or type(values['max_positions']) is not int or values['max_positions']!=(2 if model_id=='smile_pair_fixed_contracts_v1' else 1):raise ValueError('Explicit supported option position count required')
    elif kind=='venue_rules':
        fields(values,'contracts')
        contracts=[OptionContract(**row) for row in values['contracts']]
        if not contracts or len({c.symbol for c in contracts})!=len(contracts) or len({(c.instrument_id,c.venue_id) for c in contracts})!=len(contracts) or any(c.venue_id!=scope['venue_id'] or c.currency!=scope['quote_currency'] for c in contracts):raise ValueError('Unique compatible canonical option contracts required')
    else:raise ValueError('Unsupported option profile kind')


def apply_profiles(spec,options,profiles):
    from copy import deepcopy
    from .profiles import select_period
    spec,options=deepcopy(spec),deepcopy(options)
    models={'execution_cost':'research_option_premium_cost_v1','account':'funded_option_cash_account_v1','venue_rules':'option_contract_rules_v1','allocation':'smile_fixed_contracts_v1'}
    if not isinstance(profiles,dict) or not profiles or set(profiles)-set(models):raise ValueError('Explicit supported option profiles required')
    for kind,envelope in profiles.items():
        values=select_period(envelope,spec['start'],spec['end'])['parameters'];cfg=envelope['configuration'];scope=cfg['scope']
        if envelope['profile_kind']!=kind or cfg['model_id'] not in ((models[kind],'research_option_stress_cash_account_v1','research_hedged_option_account_v1','research_package_option_account_v1') if kind=='account' else (models[kind],'smile_pair_fixed_contracts_v1') if kind=='allocation' else (models[kind],)) or scope['product']!='option' or scope['quote_currency']!=spec['quote_currency'] or any(c['venue_id']!=scope['venue_id'] for c in spec['contracts']):raise ValueError('Option profile scope/model conflicts with run')
        if kind=='execution_cost':spec.update(values)
        elif kind=='account':
            spec.update({k:values[k] for k in ('initial_cash','cash_quantum')})
            if 'capital_policy' in values or spec.get('capital_policy') is not None:spec['capital_policy']=values.get('capital_policy')
            if 'hedge_policy' in values:spec['hedge_policy']=values['hedge_policy']
            if 'package_policy' in values:spec['package_policy']=values['package_policy']
        elif kind=='venue_rules':
            identities=lambda rows:{(c['symbol'],c['instrument_id'],c['venue_id']) for c in rows}
            if identities(values['contracts'])!=identities(spec['contracts']):raise ValueError('Profile canonical identity conflicts with run')
            spec['contracts']=values['contracts']
    return spec,options


class OptionStudySource(QualifiedOptionSource):
    """A native prepared view for the existing validation workflow."""
    availability_policy='available_option_quotes_v1'
    def __init__(self,directory,raw_spec,code_id,repository=None,bounds=None):
        from dataclasses import replace
        from algoLibs.market_data.types import utc
        snapshot=SnapshotReader(directory);self.directory=Path(directory);self.manifest=snapshot.manifest
        self.repository=repository or snapshot.repository
        spec=resolve_option_spec(raw_spec,'pending',code_id)
        history=None
        if bounds is not None:
            history,end=map(utc,bounds);spec=replace(spec,start=history,end=end)
        super().__init__(self.repository,spec,history)
        self.bounds=(history or spec.start,spec.end)
    def history_start(self,start,warmup):
        from algoLibs.market_data.types import utc
        earliest=min(utc(e['request']['start']) for e in self.manifest['entries'] if e['request']['dataset']=='live.quote')
        return max(earliest,start-warmup*self.spec.interval)
