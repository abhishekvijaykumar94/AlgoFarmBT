"""Versioned parameters for existing engines, accessed through repository visitors."""
import hashlib
import json
from pathlib import Path
import re
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime,timezone
from decimal import localcontext

from algoLibs.dao.query.backtest_profile_query import BacktestProfileQuery
from algoLibs.data_objects.backtest_profile_object import BacktestProfileObject
from algoLibs.data_objects.repository_info import RepositoryInfo
from algoLibs.backtest import SpotRules
from algoLibs.backtest.liquidity import LiquidityPolicy
from algoLibs.backtest.types import number,step
from algoLibs.market_data.types import utc


def fields(value,names):
    if not isinstance(value,dict) or set(value)!=set(names.split()):
        raise ValueError('Explicit supported profile fields required: '+names)


def validate_periods(periods):
    if not isinstance(periods,list) or not periods:
        raise ValueError('Explicit profile validity periods required')
    bounds=[]
    for period in periods:
        fields(period,'valid_from valid_to status evidence parameters')
        start=utc(period['valid_from']) if period['valid_from'] is not None else datetime.min.replace(tzinfo=timezone.utc)
        end=utc(period['valid_to']) if period['valid_to'] is not None else datetime.max.replace(tzinfo=timezone.utc)
        if start>=end:
            raise ValueError('Increasing UTC validity bounds required')
        evidence=period['evidence']
        fields(evidence,'source_id sha256 observed_at applicability note')
        if (not isinstance(evidence['note'],str) or not evidence['note'].strip()
                or not isinstance(evidence['source_id'],str)
                or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}',evidence['source_id'])):
            raise ValueError('Explicit evidence source identity and note required; no connection strings')
        if evidence['sha256'] is not None and (not isinstance(evidence['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',evidence['sha256'])):
            raise ValueError('Evidence SHA256 required')
        if evidence['observed_at'] is not None:
            utc(evidence['observed_at'])
        if period['status']=='verified_historical':
            if (period['valid_from'] is None or period['valid_to'] is None
                    or evidence['sha256'] is None or evidence['observed_at'] is None
                    or evidence['applicability']!='historical'):
                raise ValueError('Verified historical rules require bounded historical evidence')
        elif period['status']=='research_assumption':
            if evidence['applicability'] not in ('research','current','historical'):
                raise ValueError('Declare research evidence applicability')
        else:
            raise ValueError('Declare verified_historical or research_assumption status')
        bounds.append((start,end))
    bounds.sort()
    if any(a[1]>b[0] for a,b in zip(bounds,bounds[1:])):
        raise ValueError('Overlapping profile validity periods')


def validate_configuration(config,kind):
    fields(config,'model_id scope periods')
    scope=config['scope']
    fields(scope,'venue_id product quote_currency')
    option_models={'execution_cost':'research_option_premium_cost_v1','account':'funded_option_cash_account_v1','venue_rules':'option_contract_rules_v1','allocation':'smile_fixed_contracts_v1'}
    option_model=config['model_id'] in (*option_models.values(),'research_option_stress_cash_account_v1','research_hedged_option_account_v1','research_package_option_account_v1','smile_pair_fixed_contracts_v1')
    quote_model=config['model_id'] in ('angel_quote_v1','legacy_naive_v1','legacy_quote_cash_account_v1')
    if (type(scope['venue_id']) is not int or scope['venue_id']<=0
            or scope['product']!=('option' if option_model else 'equity_delivery' if quote_model else 'spot') or not isinstance(scope['quote_currency'],str)
            or not re.fullmatch('[A-Z][A-Z0-9]{1,15}',scope['quote_currency'])):
        raise ValueError('Explicit compatible venue, product and currency required')
    models={'execution_cost':('research_bar_next_open_v1','research_lagged_volume_v1'),
            'venue_rules':('spot_instrument_rules_v1',),'quote_brokerage':('angel_quote_v1',),
            'allocation':('long_only_budget_capped_no_redistribution_v1','legacy_naive_v1'),
            'account':('cash_spot_account_v1','legacy_quote_cash_account_v1')}
    if not (kind=='allocation' and config['model_id']=='smile_pair_fixed_contracts_v1') and config['model_id'] not in models.get(kind,()) and config['model_id']!=option_models.get(kind) and not (kind=='account' and config['model_id'] in ('research_option_stress_cash_account_v1','research_hedged_option_account_v1','research_package_option_account_v1')):
        raise ValueError('Unsupported profile model')
    if quote_model and scope['quote_currency']!='INR':
        raise ValueError('The existing quote models require INR currency')
    validate_periods(config['periods'])
    for period in config['periods']:
        fields(period,'valid_from valid_to status evidence parameters')
        values=period['parameters']
        if option_model:
            from .option_configuration import validate_profile_parameters
            if config['model_id'] in ('research_option_stress_cash_account_v1','research_hedged_option_account_v1','research_package_option_account_v1') and period['status']!='research_assumption':raise ValueError('Stress capital is a research assumption')
            validate_profile_parameters(kind,values,scope,config['model_id'])
            continue
        if kind=='allocation':
            if quote_model:
                fields(values,'cash_buffer max_tickers')
                if number(values['cash_buffer'])<0 or type(values['max_tickers']) is not int or values['max_tickers']<1:
                    raise ValueError('Nonnegative cash buffer and positive integer max_tickers required')
                continue
            fields(values,'symbol_budgets weight_caps rebalance')
            from algoFarmBT.strategies.momentum_strategy import resolve_allocation
            resolve_allocation(values['symbol_budgets'],values['weight_caps'],
                               'long_only_budget_capped_no_redistribution',values['rebalance'])
            continue
        if kind=='account':
            fields(values,'initial_cash cash_quantum initial_holdings desired_initial_allocations')
            if values['initial_holdings']!={} or values['desired_initial_allocations']!={}:
                raise ValueError('Starting holdings and desired initial allocations are unsupported; signal budgets are not holdings')
            cash=number(values['initial_cash'])
            if quote_model:
                if cash<=0 or values['cash_quantum'] is not None:
                    raise ValueError('Legacy quote accounts require positive cash and cash_quantum=null; cash rounding is unsupported')
                continue
            quantum=number(values['cash_quantum'])
            with localcontext() as context:
                context.prec=80
                if cash<=0 or quantum<=0 or step(cash,quantum)!=cash:
                    raise ValueError('Initial cash must be positive and respect currency precision')
            continue
        if kind=='quote_brokerage':
            from algoLibs.brokers.broker import validate_broker_parameters
            if scope['quote_currency']!='INR':
                raise ValueError('The existing quote broker model requires INR currency')
            validate_broker_parameters(values)
            continue
        if kind=='venue_rules':
            fields(values,'instruments')
            instruments=values['instruments']
            if not isinstance(instruments,list) or not instruments:
                raise ValueError('Explicit venue instruments required')
            symbols=set();ids=set()
            for instrument in instruments:
                fields(instrument,'symbol instrument_id lot_size tick_size min_notional')
                SpotRules(instrument['symbol'],instrument['lot_size'],instrument['tick_size'],instrument['min_notional'],'0','0','0')
                if (type(instrument['instrument_id']) is not int or instrument['instrument_id']<=0
                        or instrument['symbol'] in symbols or instrument['instrument_id'] in ids):
                    raise ValueError('Unique canonical venue/product/symbol identities required')
                symbols.add(instrument['symbol']);ids.add(instrument['instrument_id'])
            continue
        fields(values,'fee_rate fixed_fee slippage_bps execution_delay_bars liquidity_policy')
        SpotRules('validation','1','1','0',values['fee_rate'],values['fixed_fee'],values['slippage_bps'])
        if type(values['execution_delay_bars']) is not int or not 0<=values['execution_delay_bars']<=168:
            raise ValueError('Supported integer execution delay required')
        policy=values['liquidity_policy']
        if (config['model_id']=='research_lagged_volume_v1') != (policy is not None):
            raise ValueError('Execution model and liquidity policy must agree')
        if policy is not None:
            fields(policy,'max_participation impact_coefficient_bps max_age_seconds')
            parsed=LiquidityPolicy(**policy)
            if parsed.impact_bps+SpotRules('validation','1','1','0',values['fee_rate'],values['fixed_fee'],values['slippage_bps']).slippage_bps>=10000:
                raise ValueError('Combined impact and slippage must be below 10000 bps')


def validate_profile(envelope):
    from .definitions import canonical
    if not isinstance(envelope,dict) or set(envelope) != {
            'key','version','name','schema_version','profile_kind','configuration','content_sha256'}:
        raise ValueError('Explicit supported profile envelope required')
    body=dict(envelope);checksum=body.pop('content_sha256')
    if checksum != hashlib.sha256(canonical(body).encode()).hexdigest():
        raise ValueError('Profile content checksum differs')
    if (not isinstance(envelope['key'],str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}',envelope['key'])
            or type(envelope['version']) is not int or envelope['version']<1
            or not isinstance(envelope['name'],str) or not envelope['name'].strip()):
        raise ValueError('Safe profile key, positive version and name required')
    if envelope['schema_version'] != 'backtest-profile-v1' or envelope['profile_kind'] not in (
            'execution_cost','venue_rules','quote_brokerage','allocation','account'):
        raise ValueError('Unsupported profile schema or kind')
    validate_configuration(envelope['configuration'],envelope['profile_kind'])
    return envelope


def read_profile(repo,key,version):
    return validate_profile(repo.query(BacktestProfileQuery(key,version)))


def select_period(envelope,start,end):
    validate_profile(envelope)
    start,end=utc(start),utc(end)
    if start>=end:
        raise ValueError('Increasing run bounds required')
    matches=[p for p in envelope['configuration']['periods']
             if (p['valid_from'] is None or utc(p['valid_from'])<=start)
             and (p['valid_to'] is None or end<=utc(p['valid_to']))]
    if len(matches)!=1:
        raise ValueError('No single profile validity period covers this run; gaps and in-run rule changes are unsupported')
    return matches[0]


def load_references(repo,path, *, kinds=('execution_cost','venue_rules','allocation','account')):
    references=json.loads(Path(path).read_text())
    if not isinstance(references,dict) or not references or set(references)-set(kinds):
        raise ValueError('Explicit execution, venue, allocation and/or account references required')
    result={}
    for kind,reference in references.items():
        fields(reference,'key version')
        result[kind]=read_profile(repo,reference['key'],reference['version'])
    return result


def apply_profiles(spec,options,profiles,manifest=None):
    """Resolve parameters only; all prices, fees, rounding and fills stay in algoLibs."""
    if spec.get('schema')=='funded-options-v1':
        from .option_configuration import apply_profiles as apply_option_profiles
        return apply_option_profiles(spec,options,profiles)
    spec,options=deepcopy(spec),deepcopy(options)
    if not isinstance(profiles,dict) or not profiles or set(profiles)-{'execution_cost','venue_rules','allocation','account'}:
        raise ValueError('Explicit supported resolved profiles required')
    for kind,envelope in profiles.items():
        period=select_period(envelope,spec['start'],spec['end'])
        config=envelope['configuration'];scope=config['scope']
        if envelope['profile_kind']!=kind or scope['product']!='spot' or scope['quote_currency']!=spec['quote_currency']:
            raise ValueError('Profile kind, product or currency is incompatible with this run')
        if manifest is not None and any(row['venue_id']!=scope['venue_id'] for row in manifest['sources']):
            raise ValueError('Profile venue does not match qualified instruments')
        if kind=='execution_cost':
            values=period['parameters']
            for rule in spec['rules']:
                rule.update({k:str(number(values[k])) for k in ('fee_rate','fixed_fee','slippage_bps')})
            spec['execution_profile']=config['model_id']
            for key in ('execution_delay_bars','liquidity_policy'):
                options[key]=values[key]
            if options['liquidity_policy'] is not None:
                from .definitions import canonical
                options['liquidity_policy']=json.loads(canonical(asdict(LiquidityPolicy(**options['liquidity_policy']))))
        elif kind=='account':
            for key in ('initial_cash','cash_quantum'):
                spec[key]=str(number(period['parameters'][key]))
        elif kind=='venue_rules':
            instruments={row['symbol']:row for row in period['parameters']['instruments']}
            if set(instruments)!={r['symbol'] for r in spec['rules']}:
                raise ValueError('Venue profile symbols must match run instruments')
            if manifest is not None and any(instruments[row['symbol']]['instrument_id']!=row['instrument_id'] for row in manifest['sources']):
                raise ValueError('Profile canonical instrument identity differs from qualified data')
            for rule in spec['rules']:
                rule.update({k:str(number(instruments[rule['symbol']][k])) for k in ('lot_size','tick_size','min_notional')})
    return spec,options


def apply_recipe_profiles(recipe,spec,profiles):
    recipe=deepcopy(recipe)
    if spec.get('schema')=='funded-options-v1':
        if 'allocation' in profiles:recipe.update(select_period(profiles['allocation'],spec['start'],spec['end'])['parameters'])
        return recipe
    if 'allocation' in profiles:
        period=select_period(profiles['allocation'],spec['start'],spec['end'])
        recipe.update(period['parameters'])
        recipe['allocation_policy']='long_only_budget_capped_no_redistribution'
    return recipe


def initial_account_details(initial_cash,quote_currency,cash_quantum):
    """Describe initialization; do not manufacture opening positions or trades."""
    return dict(initial_cash=str(initial_cash),quote_currency=quote_currency,
                cash_quantum=str(cash_quantum) if cash_quantum is not None else None,
                initialization='cash_only_no_starting_positions_v1',initial_holdings={},desired_initial_allocations={})


def allocation_account_details(configuration):
    recipe,spec=configuration['recipe'],configuration['spec']
    return dict(initial_account_details(spec['initial_cash'],spec['quote_currency'],spec['cash_quantum']),
        allocation_policy=recipe['allocation_policy'],signal_budgets=dict(recipe['symbol_budgets']),
        weight_caps=dict(recipe['weight_caps']),rebalance=recipe['rebalance'],
        budget_meaning='Signal sizing limits; unused budgets remain cash; no initial asset purchase is requested.')


def resolve_quote_setup(profiles,start,end):
    """Validated constructor arguments for the existing quote account/allocator."""
    if not isinstance(profiles,dict) or not profiles or set(profiles)-{'allocation','account'}:
        raise ValueError('Explicit supported quote allocation/account profiles required')
    resolved=initial_account_details('100000','INR',None)
    resolved.update(allocation_policy='legacy_naive_v1',cash_buffer='1000',max_tickers=5)
    for kind,envelope in profiles.items():
        period=select_period(envelope,start,end)
        expected='legacy_naive_v1' if kind=='allocation' else 'legacy_quote_cash_account_v1'
        if envelope['profile_kind']!=kind or envelope['configuration']['model_id']!=expected:
            raise ValueError('Profile kind/model is incompatible with the quote caller')
        for key,value in period['parameters'].items():
            resolved[key]=str(number(value)) if key in ('initial_cash','cash_buffer') else value
    if number(resolved['cash_buffer'])>=number(resolved['initial_cash']):
        raise ValueError('Cash buffer must be smaller than initial cash')
    return resolved


def quote_instruments(source,symbols,scope):
    """Verify existing canonical equity identities before selecting quote models."""
    venue=scope['venue_id']
    if scope['product']!='equity_delivery' or scope['quote_currency']!='INR':
        raise ValueError('Quote models require the INR equity product/currency contract')
    if any(symbol not in source.instruments or source.instruments[symbol][1]!=venue for symbol in symbols):
        raise ValueError('Profile venue differs from canonical quote instruments')
    if not hasattr(source,'instrument_metadata'):
        raise ValueError('Canonical product/currency metadata required for quote profiles')
    metadata=source.instrument_metadata(symbols)
    for symbol in symbols:
        row=metadata.get(symbol,{})
        if (row.get('instrument_id')!=source.instruments[symbol][0] or row.get('venue_id')!=venue
                or row.get('symbol')!=symbol or row.get('asset_class')!='equity'
                or row.get('instrument_class') not in ('EQUITY','SPOT') or row.get('base_asset_type')!='EQUITY'
                or row.get('quote_currency')!='INR' or row.get('price_currency')!='INR'
                or row.get('quote_asset_type')!='FIAT' or row.get('price_asset_type')!='FIAT'
                or row.get('settlement_currency') not in (None,'INR')
                or row.get('settlement_asset_type') not in (None,'FIAT')):
            raise ValueError('Quote models require canonical INR equity product/currency metadata')
    return {symbol:dict(metadata[symbol],product='equity_delivery') for symbol in symbols}


def command(args):
    from .definitions import canonical,repository
    repo=repository()
    try:
        if args.profile_action=='show':
            return read_profile(repo,args.key,args.version)
        envelope=dict(key=args.key,version=args.version,name=args.name,schema_version='backtest-profile-v1',
                      profile_kind=args.kind,configuration=json.loads(Path(args.config).read_text()))
        envelope['content_sha256']=hashlib.sha256(canonical(envelope).encode()).hexdigest()
        validate_profile(envelope)
        return repo.save(BacktestProfileObject(envelope),RepositoryInfo(cache_domain=False))
    finally:
        repo.sql_alchemy_client_manager.engine.dispose()


def add_commands(actions):
    choices=actions.add_parser('profiles',help='Publish/read immutable execution and venue profiles').add_subparsers(
        dest='profile_action',required=True)
    publish=choices.add_parser('publish');show=choices.add_parser('show')
    for parser in (publish,show):
        parser.add_argument('--key',required=True)
        parser.add_argument('--version',type=int,required=True)
    publish.add_argument('--name',required=True)
    publish.add_argument('--kind',choices=('execution_cost','venue_rules','quote_brokerage','allocation','account'),required=True)
    publish.add_argument('--config',required=True)
