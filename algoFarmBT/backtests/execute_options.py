"""Funded options command; execution/accounting remain the existing Backtest."""
from dataclasses import replace,asdict
import json
import hashlib
from pathlib import Path
import shutil
import tempfile
import zipfile
from algoLibs.dao.data_repository import DataRepository
from algoLibs.market_data import DuckDBClientManager
from algoLibs.market_data.snapshots import SnapshotReader
from algoLibs.backtest import Backtest
from algoLibs.backtest.option_types import ContractTarget
from ..option_inputs import QualifiedOptionSource,resolve_option_spec
from .run_registry import tracked_run,bind_stage,execution_complete,pin_publication,_verify


def add_command(actions):
    parser=actions.add_parser('options',help=__doc__)
    for name in ('spec','targets','duckdb','replay','recipe'):parser.add_argument('--'+name)
    parser.add_argument('--output',required=True)
    selector=parser.add_mutually_exclusive_group();selector.add_argument('--definition');selector.add_argument('--definition-file')
    parser.add_argument('--definition-version',type=int);parser.add_argument('--overrides');parser.add_argument('--resolved-definition');parser.add_argument('--dry-run',action='store_true')


def command(args):
    if args.definition or args.definition_file:
        from .definitions import run_saved
        return run_saved(args)
    if args.definition_version is not None or args.overrides or args.resolved_definition or args.dry_run:raise ValueError('Saved selectors required for definition options')
    if args.replay:
        if args.spec or args.targets or args.duckdb or args.recipe:raise ValueError('Replay uses only frozen inputs and --output')
        origin=Path(args.replay);manifest,_=_verify(origin)
        from .execute_momentum_backtest import source_snapshot
        if manifest.get('format')!='funded-option-run-v1' or manifest['code_id']!=source_snapshot()[0]:raise ValueError('Replay requires matching pinned option code')
        from ..spot_inputs import digest
        settings=json.loads((origin/'option-settings.json').read_text())
        if (settings['configuration']!=json.loads((origin/'config.json').read_text())
            or settings['config_sha256']!=digest(origin/'config.json')
            or settings['targets_sha256']!=digest(origin/'targets.json')
            or settings['market_manifest_sha256']!=digest(origin/'market-data/manifest.json')
            or settings['data_id']!=manifest['data_id'] or settings['code_id']!=manifest['code_id']):raise ValueError('Frozen option settings disagree with replay inputs')
        if settings.get('pricing_environment') is not None:
            from algoLibs.calculators.vectorized_greek_calculator import pricing_environment
            if pricing_environment()!=settings['pricing_environment']:raise ValueError('Frozen pricing environment changed; use the archived numerical environment')
        recipe_path=origin/'recipe.json' if settings.get('recipe_sha256') is not None else None
        if recipe_path is not None and digest(recipe_path)!=settings['recipe_sha256']:raise ValueError('Frozen smile recipe changed')
        attachments={name:(origin/name).read_bytes() for name in ('definition.json','resolved-definition.json','resolved-definition.sha256') if (origin/name).is_file()}
        return run_options(origin/'config.json',None if recipe_path is not None else origin/'targets.json',args.output,replay_source=origin,recipe_path=recipe_path,history_start=settings.get('history_start'),report_context=settings.get('report_context'),additional_attachments=attachments,expected_data_id=settings['data_id'],expected_code_id=settings['code_id'],expected_native_manifest_sha256=settings['market_manifest_sha256'],expected_pricing_environment=settings.get('pricing_environment'))
    if not args.spec or not args.duckdb or bool(args.targets)==bool(args.recipe):raise ValueError('Options require spec, native source and exactly one of targets or recipe')
    client=DuckDBClientManager(path=args.duckdb)
    try:return run_options(args.spec,args.targets,args.output,data_repository=DataRepository(market_data_client_manager=client),recipe_path=args.recipe)
    finally:client.close()


def run_options(config,targets_path,destination,*,data_repository=None,replay_source=None,recipe_path=None,additional_attachments=None,native_snapshot_path=None,history_start=None,report_context=None,expected_data_id=None,expected_code_id=None,expected_native_manifest_sha256=None,expected_pricing_environment=None):
    """Freeze native inputs once, then invoke the existing Backtest on that view."""
    from .execute_momentum_backtest import source_snapshot
    from ..spot_inputs import digest
    code_id,_=source_snapshot();config_bytes=Path(config).read_bytes();target_bytes=Path(targets_path).read_bytes() if targets_path is not None else b'[]';recipe_bytes=Path(recipe_path).read_bytes() if recipe_path is not None else None;raw=json.loads(config_bytes);spec=resolve_option_spec(raw,'pending',code_id)
    if expected_code_id is not None and code_id!=expected_code_id:raise ValueError('Frozen option code identity changed')
    from algoLibs.calculators.vectorized_greek_calculator import pricing_environment
    environment=pricing_environment() if recipe_bytes is not None or spec.hedge_policy is not None else None
    if expected_pricing_environment is not None and environment!=expected_pricing_environment:raise ValueError('Frozen pricing environment changed before preparation')
    final=Path(destination)
    if final.exists():raise FileExistsError(final)
    final.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.option-run-',dir=final.parent))
    try:
        if replay_source is not None:
            shutil.copytree(Path(replay_source)/'market-data',stage/'market-data')
            snapshot=SnapshotReader(stage/'market-data')
        elif native_snapshot_path is not None:
            shutil.copytree(native_snapshot_path,stage/'market-data');snapshot=SnapshotReader(stage/'market-data')
        else:
            live=QualifiedOptionSource(data_repository,spec,history_start)
            snapshot=data_repository.prepare(live.requests,stage/'market-data',include_reference_metadata=False)
        if expected_native_manifest_sha256 is not None and digest(stage/'market-data/manifest.json')!=expected_native_manifest_sha256:raise ValueError('Frozen native snapshot identity changed')
        source=QualifiedOptionSource(snapshot.repository,spec,history_start)
        if expected_data_id is not None and source.data_id!=expected_data_id:raise ValueError('Frozen option data identity changed')
        if replay_source is None and native_snapshot_path is None and source.data_id!=live.data_id:raise ValueError('Option inputs changed while freezing')
        if replay_source is not None:
            previous=json.loads((Path(replay_source)/'manifest.json').read_text())
            from algoLibs.market_data.types import decode
            if decode(previous)['data_id']!=source.data_id:raise ValueError('Replay data identity changed')
        source.spec=replace(spec,data_id=source.data_id)
        if source_snapshot()[0]!=code_id:raise ValueError('Source changed during option preparation')
        from .definitions import canonical
        report_context=json.loads(canonical(report_context or {}))
        settings=dict(configuration=raw,pricing_environment=environment,report_context=report_context,history_start=str(history_start) if history_start is not None else None,recipe_sha256=hashlib.sha256(recipe_bytes).hexdigest() if recipe_bytes is not None else None,config_sha256=hashlib.sha256(config_bytes).hexdigest(),targets_sha256=hashlib.sha256(target_bytes).hexdigest(),data_id=source.data_id,code_id=code_id,market_manifest_sha256=digest(stage/'market-data/manifest.json'))
        return _execute_options(config,targets_path,final,source=source,stage=stage,option_settings=settings,recipe_path=recipe_path,additional_attachments=additional_attachments,report_context=report_context)
    except BaseException:
        # Preparation failures have no account; execution failures retain their
        # existing publication receipt/staging directory for investigation.
        raise


@tracked_run('options')
def _execute_options(config,targets_path,destination,*,source,stage,option_settings,recipe_path=None,additional_attachments=None,report_context=None):
    from .execute_momentum_backtest import source_snapshot,_json
    from ..spot_inputs import digest
    code_id,code_files=source_snapshot();spec=source.spec
    if code_id!=spec.code_id:raise ValueError('Source changed at option execution handoff')
    bind_stage(stage)
    config_bytes=Path(config).read_bytes();target_bytes=Path(targets_path).read_bytes() if targets_path is not None else b'[]'
    if (hashlib.sha256(config_bytes).hexdigest()!=option_settings['config_sha256'] or hashlib.sha256(target_bytes).hexdigest()!=option_settings['targets_sha256']):raise ValueError('Frozen option inputs changed at execution handoff')
    targets=[ContractTarget(**r) for r in json.loads(target_bytes)]
    (stage/'config.json').write_bytes(config_bytes);(stage/'targets.json').write_bytes(target_bytes)
    (stage/'option-settings.json').write_text(json.dumps(option_settings,sort_keys=True))
    for name,content in (additional_attachments or {}).items():
        if name not in ('definition.json','resolved-definition.json','resolved-definition.sha256'):raise ValueError('Unsupported option attachment')
        (stage/name).write_bytes(content)
    controller=None
    if recipe_path is not None:
        from algoLibs.calculators.vectorized_greek_calculator import pricing_environment
        if pricing_environment()!=option_settings['pricing_environment']:raise ValueError('Frozen pricing environment changed before execution')
        recipe_bytes=Path(recipe_path).read_bytes()
        if hashlib.sha256(recipe_bytes).hexdigest()!=option_settings['recipe_sha256']:raise ValueError('Frozen smile recipe changed at execution')
        from ..strategies.iv_smile_mean_reversion import resolve_smile_recipe,IVSmileMeanReversionStrategy
        controller=IVSmileMeanReversionStrategy(resolve_smile_recipe(json.loads(recipe_bytes)),spec)
        (stage/'recipe.json').write_bytes(recipe_bytes)
    if option_settings.get('pricing_environment') is not None:
        from algoLibs.calculators.vectorized_greek_calculator import pricing_environment
        if pricing_environment()!=option_settings['pricing_environment']:raise ValueError('Frozen pricing environment changed before execution')
    backtest=Backtest.from_prepared(spec,source,targets=targets if controller is None else None,strategy=controller);result=backtest.run();execution_complete()
    if controller is not None:
        (stage/'smile.json').write_text(_json(controller.report()))
        (stage/'generated-targets.json').write_text(_json([asdict(t) for t in backtest.target_log]))
    result_data=asdict(result);spec_data=result_data['spec'];spec_data['interval_seconds']=spec_data.pop('interval').total_seconds()
    (stage/'result.json').write_text(_json(result_data));(stage/'spec.json').write_text(_json(spec_data))
    (stage/'report.json').write_text(_json(backtest.performance_report()))
    research=backtest.research_report(context=report_context,sections={'smile':controller.report()} if controller is not None else None);(stage/'research.json').write_text(_json(research))
    if spec.hedge_policy is not None:(stage/'hedge.json').write_text(_json(research['sections']['hedging']))
    if spec.package_policy is not None:(stage/'packages.json').write_text(_json(research['sections']['packages']))
    backtest.generate_report(stage/'report.xlsx',research=research)
    (stage/'data-access.json').write_text(_json(dict(route='DataRepository -> DataRequest.accept -> configured visitor',reads=source.read_audit,data_id=source.data_id)))
    with zipfile.ZipFile(stage/'source.zip','w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,content in sorted(code_files.items()):
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;archive.writestr(info,content)
    if source_snapshot()[0]!=code_id:raise ValueError('Source changed during option execution')
    if option_settings.get('pricing_environment') is not None and pricing_environment()!=option_settings['pricing_environment']:raise ValueError('Frozen pricing environment changed during execution')
    files={p.relative_to(stage).as_posix():digest(p) for p in stage.rglob('*') if p.is_file()}
    (stage/'manifest.json').write_text(_json(dict(format='funded-option-run-v1',data_id=source.data_id,code_id=code_id,files=files)))
    (stage/'manifest.sha256').write_text(digest(stage/'manifest.json')+'\n');pin_publication(stage);stage.rename(destination)
    return dict(directory=str(destination),final_cash=result.final_cash,total_fees=result.total_fees)
