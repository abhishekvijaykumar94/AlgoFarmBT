"""Repeatable real-data technical check through the existing public spot command.

Preparation uses existing repository readers and qualification. Execution never
implements a signal, allocator, fill model, ledger or performance calculator.
"""
import argparse
from collections import defaultdict
import contextlib
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal, localcontext
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import time

from algoLibs.dao import DataRepository
from algoLibs.market_data import DataRequest, DuckDBClientManager, DuckDBDatabase
from algoLibs.market_data.types import decode, encode, utc
from algoFarmBT.backtests.execute_momentum_backtest import main as spot_command
from algoFarmBT.spot_inputs import QualifiedSpotSource, digest, qualify_price_bars
from algoFarmBT.strategies.momentum_strategy import resolve_recipe
from spot_ledger_audit import audit_run

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 1, 8, tzinfo=timezone.utc)


def write_json(path, value):
    Path(path).write_text(json.dumps(encode(value),sort_keys=True,separators=(',',':'))+'\n')


def read_json(path):
    return decode(json.loads(Path(path).read_text()))


def prepare(args):
    root = Path(args.output).resolve()
    root.mkdir(parents=True,exist_ok=False)
    original = Path(args.source).resolve()
    prices = QualifiedSpotSource(original/'prices')
    recipe = json.loads(Path(args.recipe).read_text())
    recipe = resolve_recipe(recipe)
    if recipe.vol_target != Decimal('0.50') or recipe.smoothing_span != 6 or recipe.signal_span != 9:
        raise ValueError('This fixed integration fixture requires the agreed sample parameters')
    history_start = prices.history_start(START,recipe.warmup_bars)
    report = json.loads((original/'source-comparison/qualification.json').read_text())
    report.update(start=history_start.isoformat(),end=END.isoformat(),native_file='native.jsonl')
    comparison = root/'qualification';comparison.mkdir()
    selected = []
    for value in report['comparisons']:
        a,b=max(utc(value['selection_start']),history_start),min(utc(value['selection_end']),END)
        if a>=b:
            continue
        value=dict(value,selection_start=a.isoformat(),selection_end=b.isoformat())
        value['repair_targets']=[t for t in value.get('repair_targets',[]) if a<=utc(t)<b]
        if not value['repair_targets']:
            value['repair_sources']=[]
        selected.append(value)
        for item in value['source_files']+value.get('repair_sources',[]):
            for name in (item['file'],item['file']+'.CHECKSUM'):
                if not (comparison/name).exists():
                    shutil.copyfile(original/'source-comparison'/name,comparison/name)
    report['comparisons']=selected
    native_db = root/'prices.duckdb'
    output_db = DuckDBDatabase(native_db,read_only=False)
    output_db.initialize(['public.md_bar'])
    mapping = json.loads(Path(args.parquet).read_text())
    source_client = DuckDBClientManager(parquet_sources=mapping)
    repository = DataRepository(market_data_client_manager=source_client)
    columns = ('ts','instrument_id','venue_id','interval','bar_type','open','high','low','close',
               'volume','trade_count','quote_volume','taker_buy_base_volume','taker_buy_quote_volume')
    qualified_times = {(b.symbol,b.start) for batch in QualifiedSpotSource(original/'prices',bounds=(history_start,END)) for b in batch}
    count=0;requests=[]
    try:
        with (comparison/'native.jsonl').open('w') as stream:
            for item in selected:
                request=DataRequest('public.md_bar',item['selection_start'],item['selection_end'],
                    filters=dict(instrument_id=item['instrument_id'],venue_id=item['venue_id'],interval='1h',bar_type='trade'),
                    columns=columns)
                retained=0
                for batch in repository.query(request):
                    rows=[row for row in batch if (item['symbol'],row['ts']) in qualified_times]
                    if not rows:
                        continue
                    # Test-fixture seeding only; runtime market reads use visitors.
                    with output_db.transaction(readonly=False) as connection:
                        connection.executemany('INSERT INTO public.md_bar ('+','.join('"'+c+'"' for c in columns)+') VALUES ('+
                                               ','.join('?' for _ in columns)+')',[[row[c] for c in columns] for row in rows])
                    for row in rows:
                        stream.write(json.dumps(encode(dict(symbol=item['symbol'],native=row)),sort_keys=True)+'\n')
                    retained+=len(rows);count+=len(rows)
                requests.append(dict(request=asdict(request),retained_qualified_rows=retained))
    finally:
        source_client.close();output_db.close()
    report['native_sha256']=digest(comparison/'native.jsonl')
    (comparison/'qualification.json').write_text(json.dumps(report,indent=2)+'\n')
    qualified=qualify_price_bars(comparison,root/'prices')
    # Explicit defaults prevent later Python-default changes redefining this case.
    from algoFarmBT.backtests.definitions import canonical
    (root/'recipe.json').write_text(canonical(asdict(recipe)))
    spec=json.loads(Path(args.spec).read_text())
    spec.update(start=START.isoformat(),end=END.isoformat())
    spec['assumptions']=[a for a in spec['assumptions'] if 'full 2017-2026' not in a]
    spec['assumptions'].append('Fixed technical integration sample: 1-8 January 2026 UTC; same strategy and declared research costs; no parameter search.')
    (root/'spec.json').write_text(json.dumps(spec,sort_keys=True,indent=2)+'\n')
    manifest=dict(schema='real-momentum-integration-fixture-v1',start=START,end=END,history_start=history_start,
        data_id=qualified.data_id,parent_data_id=prices.data_id,native_rows=count,
        preparation_route='DataRepository.query -> DataRequest.accept -> DuckDB Parquet visitor -> existing qualify_price_bars',
        native_requests=requests,parquet_sources={p:digest(p) for paths in mapping.values() for p in paths},
        files={name:digest(root/name) for name in ('prices.duckdb','recipe.json','spec.json','prices/manifest.json','prices/manifest.sha256')})
    write_json(root/'fixture.json',manifest)
    print(json.dumps(dict(fixture=str(root),native_rows=count,data_id=qualified.data_id)))


def financial_hash(value):
    """Assertion serialization only: ignore decimal spelling, preserve exact values."""
    def normalize(item):
        if isinstance(item,Decimal):
            with localcontext() as context:
                context.prec=max(80,len(item.as_tuple().digits))
                return {'decimal':str(item.normalize()) if item else '0'}
        if isinstance(item,datetime):return {'utc':item.isoformat()}
        if isinstance(item,dict):return {k:normalize(v) for k,v in item.items()}
        if isinstance(item,(list,tuple)):return [normalize(v) for v in item]
        return item
    return hashlib.sha256(json.dumps(normalize(value),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def run(args):
    started=time.monotonic()
    fixture=Path(args.fixture).resolve();output=Path(args.output).resolve()
    baseline=Path(args.baseline)
    metadata=read_json(fixture/'fixture.json')
    for name,sha in metadata['files'].items():
        if digest(fixture/name)!=sha:raise ValueError('Fixture changed: '+name)
    from sqlalchemy.engine import make_url
    url=make_url(os.environ['postgres_url'])
    if url.host not in ('127.0.0.1','localhost') or url.database!='algofarm_migration_test':
        raise ValueError('Use the isolated local algofarm_migration_test database')
    output.mkdir(parents=True,exist_ok=False)
    commands=[]
    def command(*values):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            spot_command(list(map(str,values)))
        text=log.getvalue();commands.append(dict(arguments=list(map(str,values)),output=json.loads(text)))
        write_json(output/'commands.json',commands)
        return commands[-1]['output']
    key='real-hourly-momentum-integration-v1'
    command('definitions','migrate')
    declared=command('definitions','publish','--key',key,'--version',1,'--name','Fixed real hourly momentum integration case',
        '--snapshot',fixture/'prices','--spec',fixture/'spec.json','--recipe',fixture/'recipe.json',
        '--duckdb',fixture/'prices.duckdb','--trace')
    assert command('definitions','show','--key',key,'--version',1)==declared
    command('momentum','--definition',key,'--definition-version',1,'--dry-run','--output',output/'preview')
    assert not (output/'preview/result.json').exists()
    command('momentum','--definition',key,'--definition-version',1,'--resolved-definition',output/'preview/resolved-definition.json','--output',output/'database-run')
    command('momentum','--snapshot',fixture/'prices','--spec',fixture/'spec.json','--recipe',fixture/'recipe.json',
        '--duckdb',fixture/'prices.duckdb','--trace','--output',output/'file-control')
    saved_url=os.environ.pop('postgres_url')
    try:
        command('momentum','--definition-file',output/'database-run/definition.json',
            '--resolved-definition',output/'database-run/resolved-definition.json','--output',output/'offline-run')
    finally:os.environ['postgres_url']=saved_url
    # Same economics through the profile-backed definition resolver. Do not
    # regenerate the fixture or update the established financial baseline.
    from algoFarmBT.backtests.definitions import canonical as profile_json
    raw_spec=json.loads((fixture/'spec.json').read_text())
    source=QualifiedSpotSource(fixture/'prices')
    evidence=dict(source_id='fixed-integration-research',sha256=None,observed_at=None,
                  applicability='research',note='Pinned technical integration assumptions; not certified venue terms.')
    scope=dict(venue_id=source.manifest['sources'][0]['venue_id'],product='spot',quote_currency='USDT')
    costs=dict(fee_rate='0.001',fixed_fee='0',slippage_bps='5',execution_delay_bars=0,liquidity_policy=None)
    instruments=[dict(symbol=r['symbol'],instrument_id=next(s['instrument_id'] for s in source.manifest['sources']
                       if s['symbol']==r['symbol']),lot_size='0.000001',tick_size='0.01',min_notional='10') for r in raw_spec['rules']]
    refs={};profiles={}
    for kind,model,params in (('execution_cost','research_bar_next_open_v1',costs),
                              ('venue_rules','spot_instrument_rules_v1',dict(instruments=instruments)),
                              ('allocation','long_only_budget_capped_no_redistribution_v1',
                               dict(symbol_budgets=dict(BTCUSDT='0.50',ETHUSDT='0.25',SOLUSDT='0.25'),
                                    weight_caps=dict(BTCUSDT='0.50',ETHUSDT='0.25',SOLUSDT='0.25'),rebalance=True)),
                              ('account','cash_spot_account_v1',dict(initial_cash='10000',cash_quantum='0.01',
                               initial_holdings={},desired_initial_allocations={}))):
        path=output/(kind+'.json')
        path.write_text(profile_json(dict(model_id=model,scope=scope,periods=[dict(valid_from=None,
            valid_to=None,status='research_assumption',evidence=evidence,parameters=params)])))
        profile_key='real-hourly-momentum-'+kind+'-v1'
        profiles[kind]=command('profiles','publish','--key',profile_key,'--version',1,
            '--name','Fixed real hourly momentum '+kind,'--kind',kind,'--config',path)
        assert command('profiles','show','--key',profile_key,'--version',1)==profiles[kind]
        refs[kind]=dict(key=profile_key,version=1)
    references=output/'profile-references.json';references.write_text(profile_json(refs))
    profile_key='real-hourly-momentum-profile-integration-v1'
    # Version 1 retains the original cost/venue-only definition from ticket22.
    profile_version=2
    profiled=command('definitions','publish','--key',profile_key,'--version',profile_version,
        '--name','Fixed real hourly momentum profile integration case','--snapshot',fixture/'prices',
        '--spec',fixture/'spec.json','--recipe',fixture/'recipe.json','--duckdb',fixture/'prices.duckdb',
        '--trace','--profiles',references)
    assert profiled['configuration']['profiles']==profiles
    command('momentum','--definition',profile_key,'--definition-version',profile_version,'--dry-run','--output',output/'profile-preview')
    command('momentum','--definition',profile_key,'--definition-version',profile_version,
        '--resolved-definition',output/'profile-preview/resolved-definition.json','--output',output/'profile-run')
    saved_url=os.environ.pop('postgres_url')
    try:
        command('momentum','--definition-file',output/'profile-run/definition.json',
            '--resolved-definition',output/'profile-run/resolved-definition.json','--output',output/'profile-offline-run')
    finally:os.environ['postgres_url']=saved_url
    bars={(b.symbol,b.start):b for batch in QualifiedSpotSource(fixture/'prices') for b in batch}
    audits={};canonical=None;hashes=None
    for name in ('database-run','file-control','offline-run','profile-run','profile-offline-run'):
        folder=output/name
        result=read_json(folder/'result.json');result['spec'].pop('code_id')
        economics=dict(result=result,targets=read_json(folder/'targets.json'),report=read_json(folder/'report.json'),signals=read_json(folder/'signals.json'))
        if canonical is None:
            canonical=economics;hashes={k:financial_hash(v) for k,v in economics.items()}
        else:assert economics==canonical,name+' differs financially from the saved-definition run'
        audits[name]=audit_run(folder,bars)
        assert audits[name]['fills']>0,name+' produced no fills'
        manifest=read_json(folder/'manifest.json')
        assert digest(folder/'manifest.json')==(folder/'manifest.sha256').read_text().strip()
        for artifact,sha in manifest['files'].items():assert digest(folder/artifact)==sha,artifact
        access=read_json(folder/'data-access.json')
        assert access['route']=='DataRepository.query -> DataRequest.accept -> backend visitor'
        assert access['reads'] and all(r['rows']>0 and r['complete'] for r in access['reads'])
        assert (folder/'report.xlsx').stat().st_size>0
        if name.startswith('profile-'):
            frozen=json.loads((folder/'resolved-definition.json').read_text())
            assert frozen['configuration']['profiles']==profiles
            context=read_json(folder/'research.json')['run_details']['context']
            assert context['profiles']==profiles
            assert context['allocation_account']==frozen['allocation_account']
            setup=frozen['allocation_account']
            assert setup['signal_budgets']==dict(BTCUSDT='0.50',ETHUSDT='0.25',SOLUSDT='0.25')
            assert setup['initial_cash']=='10000' and setup['initial_holdings']=={} and setup['desired_initial_allocations']=={}
            assert result['equity'][0]['cash']==10000 and all(q==0 for _,q in result['equity'][0]['quantities'])
    traces=output/'database-run/calculation-trace.jsonl'
    points=0;active=defaultdict(int)
    for line in traces.open():
        point=decode(json.loads(line));points+=1
        assert len(point['horizon_forecasts'])==6
        if START<=point['time']<END and point['target_weight']>0:active[point['symbol']]+=1
    assert set(active)=={'BTCUSDT','ETHUSDT','SOLUSDT'},'All assets must exercise nonzero signal targets'
    reference=dict(schema='real-momentum-integration-baseline-v1',fixture_sha256=digest(fixture/'fixture.json'),
                   economic_hashes=hashes,signal_points=points,active_signal_points=dict(active),audit=audits['database-run'])
    if args.establish_baseline:
        with baseline.open('x') as stream:json.dump(reference,stream,indent=2);stream.write('\n')
    else:
        assert reference==json.loads(baseline.read_text()),'Fixed integration baseline changed; inspect before updating it'
    # A study needs a training declaration. Keep the protected fixture intact:
    # use its first run hour for that declaration and score the remaining167h.
    study_start=START+timedelta(hours=1)
    plan=dict(schema='chronological-validation-v2',name='fixed-real-template-integration',
        hypothesis='Technical parity of saved study-template and existing file execution',
        capital_policy='independent_reset_accounts',selection_rule='frozen_recipe',
        recipe_sha256=hashlib.sha256(profile_json(profiled['configuration']['recipe']).encode()).hexdigest(),
        inspected_through=None,prior_trials=dict(status='unknown'),
        statistics=dict(seed=23,block_days=2,replications=200,confidence=.95,iid_assumption=False,benchmark_annual_sharpe='0'),
        mode='holdout',bounds=dict(start=START.isoformat(),end=END.isoformat()),designation='development',
        window=dict(train_bars=1,test_bars=167,step_bars=167,gap_bars=0,partial_final_fold='reject'),
        feature_history_policy='restart_from_declared_warmup',max_evaluations=1)
    plan_path=output/'template-plan.json';plan_path.write_text(profile_json(plan))
    template_key='real-hourly-momentum-study-integration-v1'
    template=command('templates','publish','--key',template_key,'--version',1,'--name','Fixed real study-template integration',
        '--definition',profile_key,'--definition-version',profile_version,'--plan',plan_path,'--portable')
    command('validate','--template',template_key,'--template-version',1,'--dry-run','--output',output/'template-preview')
    command('validate','--template',template_key,'--template-version',1,
        '--resolved-plan',output/'template-preview/resolved-plan.json','--output',output/'template-study')
    # Use the ordinary file-input validation command so its declared warmup
    # window matches exactly; unbounded momentum consumes all supplied history.
    control_plan=dict(plan,recipe_sha256=digest(fixture/'recipe.json'))
    control_plan_path=output/'template-control-plan.json';control_plan_path.write_text(profile_json(control_plan))
    file_args=('validate','--snapshot',fixture/'prices','--spec',fixture/'spec.json','--recipe',fixture/'recipe.json',
               '--plan',control_plan_path,'--duckdb',fixture/'prices.duckdb','--trace')
    command(*file_args,'--dry-run','--output',output/'template-file-preview')
    command(*file_args,'--resolved-plan',output/'template-file-preview/resolved-plan.json','--output',output/'template-file-control')
    saved_url=os.environ.pop('postgres_url')
    try:
        command('validate','--replay',output/'template-study','--output',output/'template-replay')
    finally:os.environ['postgres_url']=saved_url
    study_finances=None;study_audits={}
    for name,folder in [('template',output/'template-study/cases/fold-001/run'),
                        ('file',output/'template-file-control/cases/fold-001/run'),('replay',output/'template-replay/cases/fold-001/run')]:
        result=read_json(folder/'result.json');result['spec'].pop('code_id')
        actual=dict(result=result,targets=read_json(folder/'targets.json'),report=read_json(folder/'report.json'),signals=read_json(folder/'signals.json'))
        if study_finances is None:study_finances=actual
        else:assert actual==study_finances,'Template study differs from equivalent file control or portable replay'
        study_audits[name]=audit_run(folder,bars)
        assert study_audits[name]['fills']>0
    study_verification=dict(template=dict(key=template_key,version=1,sha256=template['content_sha256']),
        start=study_start,end=END,evaluation_count=1,audits=study_audits,
        economic_hashes={k:financial_hash(v) for k,v in study_finances.items()})
    # Index recovery consumes existing seals, including the offline runs above;
    # it must not execute accounts or rewrite frozen inputs or report artifacts.
    registry=[];offline_receipts=0
    for receipt in sorted((output/'.backtest-runs').glob('*.json')):
        if receipt.name.endswith(('.snapshot.json','.publication.json')):continue
        journal=json.loads(receipt.read_text());record=journal['record']
        offline_receipts+=journal['index_status']=='offline'
        snapshot=Path(record['snapshot_uri']);frozen=(snapshot.read_bytes(),snapshot.stat().st_mtime_ns)
        folder=Path(record['artifact_uri']);seal=(folder/'manifest.sha256').read_bytes()
        recovered=command('runs','reconcile','--receipt',receipt)
        repeated=command('runs','reconcile','--receipt',receipt)
        assert recovered==repeated,'Run indexing is not idempotent'
        assert recovered['index_status']=='indexed'
        shown=command('runs','show','--id',record['run_id'])
        assert shown==recovered['record']
        assert shown['execution_status']=='succeeded' and shown['publication_status']=='published'
        assert (snapshot.read_bytes(),snapshot.stat().st_mtime_ns)==frozen
        assert (folder/'manifest.sha256').read_bytes()==seal
        report_name='validation.json' if shown['kind'] in ('validation','replay') else 'report.json'
        canonical_report=read_json(folder/report_name)
        projected=decode(shown['summary'])
        if shown['kind'] in ('validation','replay'):
            assert projected['primary']==canonical_report['primary']
            assert len(projected['folds'])==len(canonical_report['folds'])
            for actual,canonical_fold in zip(projected['folds'],canonical_report['folds']):
                assert actual['metrics']==canonical_fold['metrics']
                assert 'path' not in actual and 'daily' not in actual
            assert 'oos_segments' not in projected
        else:
            assert projected==canonical_report
        assert shown['manifest_sha256']==seal.decode().strip()
        assert shown['data_id']==metadata['data_id']
        if shown['parent_id'] is not None:
            parent=command('runs','show','--id',shown['parent_id'])
            assert folder.is_relative_to(Path(parent['artifact_uri']))
        registry.append(dict(run_id=shown['run_id'],kind=shown['kind'],parent_id=shown['parent_id'],artifact_uri=shown['artifact_uri']))
    assert len(registry)==11,'Expected five ordinary runs, three studies and their three children'
    assert offline_receipts>=3,'Offline metadata recovery was not exercised'
    write_json(output/'commands.json',commands)
    summary=dict(status='passed',parameters=declared['configuration']['recipe'],start=START,end=END,
        fixture=str(fixture),data_id=metadata['data_id'],definition_sha256=declared['content_sha256'],
        economic_hashes=hashes,audits=audits,signal_points=points,active_signal_points=dict(active),
        profiles={kind:dict(key=p['key'],version=p['version'],sha256=p['content_sha256']) for kind,p in profiles.items()},
        study_template=study_verification,
        run_registry=dict(records=registry,offline_receipts_reconciled=offline_receipts,status='verified'),
        saved_results=[str(output/x) for x in audits],baseline=str(baseline),elapsed_seconds=round(time.monotonic()-started,2))
    write_json(output/'verification.json',summary)
    print(json.dumps(dict(status='passed',output=str(output),audit=audits['database-run'],elapsed_seconds=summary['elapsed_seconds'])))


if __name__=='__main__':
    if not __debug__:
        raise RuntimeError('Run the integration verifier without Python optimization flags')
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_subparsers(dest='action',required=True)
    seed=actions.add_parser('prepare')
    for key in ('source','parquet','recipe','spec','output'):seed.add_argument('--'+key,required=True)
    execute=actions.add_parser('run')
    for key in ('fixture','output','baseline'):execute.add_argument('--'+key,required=True)
    execute.add_argument('--establish-baseline',action='store_true')
    args=parser.parse_args()
    (prepare if args.action=='prepare' else run)(args)
