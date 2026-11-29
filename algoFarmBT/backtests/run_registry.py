"""Publication metadata around existing runners; never executes an account itself."""
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import asdict
from functools import wraps
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import shutil
import tempfile
from uuid import uuid4

from algoLibs.data_objects.repository_info import RepositoryInfo
from algoLibs.data_objects.backtest_run_object import BacktestRunObject
from algoLibs.dao.query.backtest_run_query import BacktestRunQuery
from algoLibs.market_data.types import decode
from ..spot_inputs import digest

_active = ContextVar('backtest_publication', default=None)


def _canonical(value):
    from .definitions import canonical
    return canonical(value)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _atomic(path, value):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent,
                                     prefix='.'+path.name+'-', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(_canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _document(path, *, retain=True):
    path = Path(path)
    raw = path.read_bytes()
    entry = dict(uri=str(path.resolve()), sha256=hashlib.sha256(raw).hexdigest())
    if retain:
        entry['content'] = json.loads(raw)
    return entry


def _snapshot(arguments):
    if arguments.get('study') is not None:
        study = Path(arguments['study'])
        resolved = decode(json.loads((study/'resolved-plan.json').read_text()))
        return dict(inputs=dict(source_study=_document(study/'manifest.json'),
                                resolved_plan=_document(study/'resolved-plan.json')),
                    options=json.loads(_canonical(resolved['options'])), attachments={})
    inputs = {}
    for key in ('config','recipe_path','recipe','plan_path','targets_path','auxiliary_path'):
        value = arguments.get(key)
        if value is not None:
            inputs[key] = _document(value, retain=key not in ('targets_path','auxiliary_path'))
    if arguments.get('snapshot') is not None:
        inputs['qualification'] = _document(Path(arguments['snapshot'])/'manifest.json')
    liquidity = arguments.get('liquidity_path') or arguments.get('liquidity_snapshot')
    if liquidity is not None:
        inputs['liquidity'] = _document(Path(liquidity)/'manifest.json')
    if arguments.get('recipe_schedule') is not None:
        inputs['recipe_schedule'] = [dict(item,recipe_path=str(item['recipe_path']),recipe=_document(item['recipe_path']))
                                     for item in arguments['recipe_schedule']]
    options = {}
    for key in ('retain_trace','annualisation_hours','benchmark_weights','fixed_reference_weights',
                'report_context','execution_delay_bars','excluded_symbols','excluded_horizons',
                'liquidity_policy','source_bounds','portable','template_receipt','strategy','quote_settings','option_settings'):
        if key in arguments:
            options[key] = json.loads(_canonical(arguments[key]))
    if 'data_repository' in arguments:
        options['market_access'] = ('repository_query_visitor' if arguments['data_repository'] is not None else 'qualified_files')
    attachments = {}
    for name, content in (arguments.get('additional_attachments') or arguments.get('attachments') or {}).items():
        if not callable(content):
            entry = dict(sha256=hashlib.sha256(content).hexdigest())
            if name in ('definition.json','resolved-definition.json','resolved-definition.sha256'):
                entry['content'] = json.loads(content) if name.endswith('.json') else content.decode()
            attachments[name] = entry
    resolved = {}
    try:
        option=inputs.get('config',{}).get('content',{}).get('schema')=='funded-options-v1'
        if option:
            from .execute_momentum_backtest import source_snapshot
            from ..option_inputs import resolve_option_spec
            if arguments.get('source') is not None:spec=arguments['source'].spec
            else:
                from .option_configuration import OptionStudySource
                source=OptionStudySource(arguments['snapshot'],inputs['config']['content'],source_snapshot()[0],arguments.get('data_repository'))
                spec=resolve_option_spec(inputs['config']['content'],source.data_id,source_snapshot()[0])
            resolved['spec']=asdict(spec);resolved['spec']['interval_seconds']=resolved['spec'].pop('interval').total_seconds()
        elif arguments.get('snapshot') is not None and arguments.get('config') is not None:
            from .execute_momentum_backtest import resolve_run_spec, source_snapshot
            from ..spot_inputs import QualifiedSpotSource
            source = QualifiedSpotSource(arguments['snapshot'], bounds=arguments.get('source_bounds'))
            spec, seconds = resolve_run_spec(inputs['config']['content'], source.data_id, source_snapshot()[0])
            resolved['spec'] = asdict(spec)
            resolved['spec'].pop('interval')
            resolved['spec']['interval_seconds'] = seconds
        recipe = arguments.get('recipe_path') or arguments.get('recipe')
        if recipe is not None:
            from ..strategies.momentum_strategy import load_recipe
            if option:
                from ..strategies.iv_smile_mean_reversion import resolve_smile_recipe
                resolved['recipe']=asdict(resolve_smile_recipe(inputs['recipe_path' if 'recipe_path' in inputs else 'recipe']['content']))
            else:resolved['recipe'] = asdict(load_recipe(recipe))
    except (ValueError, TypeError, KeyError) as error:
        # Rejected cases still receive an attempted-execution receipt. The
        # authoritative runner performs its usual validation and raises.
        resolved['validation_error'] = type(error).__name__
    return json.loads(_canonical(dict(inputs=inputs, options=options, attachments=attachments, resolved=resolved)))


def _verify(directory):
    """Verify both the seal and complete inventory before indexing publication."""
    directory = Path(directory)
    manifest_path = directory/'manifest.json'
    sha = digest(manifest_path)
    if sha != (directory/'manifest.sha256').read_text().strip():
        raise ValueError('Run manifest hash mismatch')
    manifest = decode(json.loads(manifest_path.read_text()))
    for name, expected in manifest['files'].items():
        path = (directory/name).resolve()
        if not path.is_relative_to(directory.resolve()) or path.is_symlink():
            raise ValueError('Run artifact escapes its directory')
        if digest(path) != expected:
            raise ValueError('Run artifact hash mismatch: '+name)
    actual = {p.relative_to(directory).as_posix() for p in directory.rglob('*') if p.is_file()}
    if actual != set(manifest['files']) | {'manifest.json','manifest.sha256'}:
        raise ValueError('Run artifact inventory mismatch')
    return manifest, sha


def _verify_inputs(record, directory, manifest):
    """Bind an export seal to its frozen request, including interrupted writes."""
    snapshot = record['snapshot']
    if record['data_id'] is not None and record['data_id'] != manifest.get('data_id'):
        raise ValueError('Run data identity differs from frozen execution')
    if record['code_id'] is not None and record['code_id'] != manifest.get('code_id'):
        raise ValueError('Run code identity differs from frozen execution')
    inputs = snapshot['inputs']
    study = record['kind'] in ('validation','robustness','capacity')
    prefix = 'common/' if study else ''
    for key, name in (('recipe_path','recipe.json'),('recipe',prefix+'recipe.json'),
                      ('plan_path','common/plan.json'),('targets_path','targets.json'),
                      ('auxiliary_path',prefix+'auxiliary.json')):
        if key in inputs and digest(directory/name) != inputs[key]['sha256']:
            raise ValueError('Export differs from frozen input: '+key)
    if study and 'config' in inputs and digest(directory/'common/spec.json') != inputs['config']['sha256']:
        raise ValueError('Export differs from frozen input: config')
    expected = snapshot.get('resolved',{}).get('spec')
    if expected is not None and not study:
        actual = decode(json.loads((directory/'spec.json').read_text()))
        if _canonical(actual) != _canonical(expected):
            raise ValueError('Export differs from frozen input: resolved spec')
    for name, entry in snapshot['attachments'].items():
        if digest(directory/name) != entry['sha256']:
            raise ValueError('Export differs from frozen input attachment: '+name)
    receipt = snapshot['options'].get('template_receipt')
    if study and receipt is not None:
        if json.loads((directory/'common/resolved-template.json').read_text()) != receipt:
            raise ValueError('Export differs from frozen input: template')
    if record['kind'] == 'replay':
        from .validation import _experiment
        if _experiment(decode(inputs['resolved_plan']['content'])) != _experiment(decode(json.loads((directory/'resolved-plan.json').read_text()))):
            raise ValueError('Replay differs from frozen input experiment')
    if record['kind'] == 'options':
        settings=snapshot['options']['option_settings']
        if (json.loads((directory/'option-settings.json').read_text())!=settings
                or digest(directory/'config.json')!=inputs['config']['sha256']
                or digest(directory/'market-data/manifest.json')!=settings['market_manifest_sha256']
                or manifest['data_id']!=settings['data_id'] or manifest['code_id']!=settings['code_id']):
            raise ValueError('Option export differs from frozen inputs')
    if record['kind'] == 'quote':
        if json.loads((directory/'quote-settings.json').read_text()) != snapshot['options']['quote_settings']:
            raise ValueError('Export differs from frozen input: quote settings')
    binding = {key:record[key] for key in ('run_id','parent_id','resolved_input_sha256')}
    binding['manifest_sha256'] = digest(directory/'manifest.json')
    if json.loads(Path(record['publication_receipt_uri']).read_text()) != binding:
        raise ValueError('Export run identity or seal differs from retained execution')


def _summary(directory, kind):
    """Project canonical metadata; account paths remain in their sealed files."""
    name = dict(validation='validation.json', replay='validation.json',
                robustness='comparison.json', capacity='comparison.json').get(kind,'report.json')
    raw = json.loads((directory/name).read_text())
    if kind in ('validation','replay'):
        value = decode(raw)
        value.pop('oos_segments',None)
        for fold in value['folds']+([value['continuous']] if 'continuous' in value else []):
            fold.pop('path',None)
            fold.pop('daily',None)
        from .execute_momentum_backtest import _json
        return json.loads(_json(value))
    return raw


def _index(journal, path):
    """A failed metadata write must not change an already completed account."""
    if not os.environ.get('postgres_url'):
        journal['index_status'] = 'offline'
    else:
        repo = None
        try:
            from .definitions import repository
            repo = repository()
            journal['record'] = repo.save(BacktestRunObject(journal['record']), RepositoryInfo(cache_domain=False))
            journal['index_status'] = 'indexed'
            journal.pop('index_error', None)
        except Exception as error:
            journal['index_status'] = 'pending'
            journal['index_error'] = type(error).__name__
            print('Backtest metadata indexing pending; recovery receipt: '+str(path), file=sys.stderr)
        finally:
            if repo is not None:
                repo.sql_alchemy_client_manager.engine.dispose()
    _atomic(path, journal)


class Publication:
    def __init__(self, kind, destination, snapshot, *, retain_output=True):
        self.destination = Path(destination).resolve()
        self.snapshot = snapshot
        self.parent = _active.get()
        self.stage = None
        self.children = []
        self.financial_status = 'running'
        identifier = uuid4().hex
        logical = self.destination
        ancestor = self.parent
        while ancestor is not None:
            if ancestor.stage is not None and logical.is_relative_to(ancestor.stage):
                logical = Path(ancestor.journal['record']['artifact_uri'])/logical.relative_to(ancestor.stage)
            ancestor = ancestor.parent
        receipts = self.parent.path.parent if self.parent else self.destination.parent/'.backtest-runs'
        receipts.mkdir(parents=True, exist_ok=True)
        self.path = receipts/(identifier+'.json')
        snapshot_path = receipts/(identifier+'.snapshot.json')
        _atomic(snapshot_path, snapshot)
        context = snapshot['options'].get('report_context') or {}
        definition = context.get('definition') or {}
        template = context.get('study_template') or {}
        if not definition and template:
            definition = dict(key=template.get('definition_key'), version=template.get('definition_version'))
        from .execute_momentum_backtest import source_snapshot
        inherited = self.parent.journal['record'] if self.parent else {}
        record = dict(run_id=identifier, parent_id=inherited.get('run_id'), kind=kind, started_at=_now(),
            parent_receipt=str(self.parent.path) if self.parent else None,
            finished_at=None, artifact_uri=str(logical) if retain_output else None,
            retained_uri=str(self.destination) if retain_output else None,
            snapshot=snapshot, snapshot_uri=str(snapshot_path), resolved_input_sha256=digest(snapshot_path),
            publication_receipt_uri=str(receipts/(identifier+'.publication.json')),
            definition_key=definition.get('key', inherited.get('definition_key')),
            definition_version=definition.get('version', inherited.get('definition_version')),
            template_key=template.get('key', inherited.get('template_key')),
            template_version=template.get('version', inherited.get('template_version')),
            execution_status='running', publication_status='pending', revision=0,
            data_id=snapshot.get('resolved',{}).get('spec',{}).get('data_id'),
            code_id=source_snapshot()[0], summary=None, artifacts={},
            manifest_sha256=None, error=None)
        self.journal = dict(schema='backtest-index-receipt-v1', record=record)
        if self.parent:
            self.parent.children.append(self)
            self.parent.journal.setdefault('children', []).append(str(self.path))
            _atomic(self.parent.path, self.parent.journal)
        _atomic(self.path, self.journal)
        _index(self.journal, self.path)

    def finish(self):
        manifest, sha = _verify(self.destination)
        _verify_inputs(self.journal['record'], self.destination, manifest)
        summary = _summary(self.destination, self.journal['record']['kind'])
        decoded = decode(summary)
        failed = any(row.get('status') == 'failed' for row in decoded.get('folds', decoded.get('cases', [])))
        failed = failed or decoded.get('continuous', {}).get('status') == 'failed'
        record = self.journal['record']
        record.update(execution_status='failed' if failed else 'succeeded',
                      publication_status='pending_parent' if self.parent else 'published', finished_at=_now(),
                      retained_uri=str(self.destination),
                      data_id=manifest.get('data_id'), code_id=manifest.get('code_id'),
                      summary=summary, manifest_sha256=sha, artifacts=manifest['files'],
                      revision=record['revision']+1)
        _index(self.journal, self.path)
        if not self.parent:
            self.publish_children()

    def fail(self, error):
        record = self.journal['record']
        retained = self.stage or self.destination
        self.journal['retained_relative'] = os.path.relpath(retained, self.destination)
        artifacts = {p.relative_to(retained).as_posix():digest(p) for p in retained.rglob('*') if p.is_file()} if retained.is_dir() else {}
        record.update(execution_status=self.financial_status if self.financial_status != 'running' else 'failed',
                      publication_status='failed', finished_at=_now(),
                      retained_uri=str(retained), artifacts=artifacts,
                      error=dict(type=type(error).__name__, phase='publication' if self.financial_status != 'running' else 'execution'),
                      revision=record['revision']+1)
        _index(self.journal, self.path)

    def publish_children(self):
        for child in self.children:
            record = child.journal['record']
            if record['publication_status'] == 'pending_parent':
                directory = Path(record['artifact_uri'])
                _, sha = _verify(directory)
                if sha != record['manifest_sha256']:
                    raise ValueError('Child publication changed after execution')
                record.update(publication_status='published', retained_uri=str(directory),
                              revision=record['revision']+1)
                _index(child.journal, child.path)
            elif record['publication_status'] == 'failed':
                retained = Path(record['retained_uri'])
                if self.stage is not None and retained.is_relative_to(self.stage):
                    moved = Path(self.journal['record']['artifact_uri'])/retained.relative_to(self.stage)
                    if moved.exists():
                        record.update(retained_uri=str(moved), revision=record['revision']+1)
                        _index(child.journal, child.path)
            child.publish_children()


def bind_stage(stage):
    """Map child paths from the existing staging tree to its final location."""
    current = _active.get()
    if current is not None:
        current.stage = Path(stage).resolve()
        record = current.journal['record']
        record.update(retained_uri=str(current.stage),revision=record['revision']+1)
        _index(current.journal,current.path)


def execution_complete():
    """Existing account returned successfully; later failures concern export."""
    current = _active.get()
    if current is not None:
        current.financial_status = ('failed' if any(child.journal['record']['execution_status']=='failed'
                                                   for child in current.children) else 'succeeded')
        record = current.journal['record']
        record.update(execution_status=current.financial_status, revision=record['revision']+1)
        _index(current.journal, current.path)


def pin_publication(directory):
    """Pin a verified seal before the existing atomic directory publication.

    Execution metadata lives outside deterministic financial artifact bundles.
    The receipt may advance while replay is staged, then becomes immutable with
    its published run. Reconciliation only reads it.
    """
    current = _active.get()
    if current is not None:
        manifest, sha = _verify(directory)
        record = current.journal['record']
        if record['code_id'] is not None and record['code_id'] != manifest.get('code_id'):
            raise ValueError('Run code identity changed before publication')
        if record['data_id'] is not None and record['data_id'] != manifest.get('data_id'):
            raise ValueError('Run data identity changed before publication')
        binding = {key:record[key] for key in ('run_id','parent_id','resolved_input_sha256')}
        binding['manifest_sha256'] = sha
        _atomic(Path(record['publication_receipt_uri']), binding)
        record.update(manifest_sha256=sha,data_id=manifest.get('data_id'),
                      code_id=manifest.get('code_id'),revision=record['revision']+1)
        _index(current.journal,current.path)


def retain_failed_stage():
    return _active.get() is not None


def finish_without_export(summary, data_id):
    current = _active.get()
    if current is not None:
        from .execute_momentum_backtest import _json
        record = current.journal['record']
        record.update(summary=json.loads(_json(summary)), data_id=data_id,
                      finished_at=_now(), revision=record['revision']+1)
        _index(current.journal, current.path)


@contextmanager
def publication_workspace(*, prefix, dir):
    """Keep failed replay exports available to the existing failure receipt."""
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=dir))
    try:
        yield str(path)
    except BaseException:
        if not retain_failed_stage():
            shutil.rmtree(path, ignore_errors=True)
        raise
    else:
        shutil.rmtree(path, ignore_errors=True)


def record_case_failure(folder, case, error):
    """Retain cases rejected before they reach the ordinary runner."""
    current = _active.get()
    if current is None:
        return
    destination = Path(folder).resolve()/'run'
    for child in current.children:
        if child.destination == destination:
            if not Path(child.journal['record']['retained_uri']).exists():
                child.stage = Path(folder).resolve()
                child.fail(error)
            return
    publication = Publication('case', destination,
        dict(inputs=dict(case=_document(Path(folder)/'case.json')), options={}, attachments={}))
    publication.stage = Path(folder).resolve()
    publication.fail(error)


def tracked_run(kind):
    """Wrap existing public entry points, leaving their return values unchanged."""
    def decorate(function):
        signature = inspect.signature(function)
        @wraps(function)
        def call(*args, **kwargs):
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            arguments = bound.arguments
            retain_output = arguments['destination'] is not None
            destination = (Path(arguments['destination']).resolve() if retain_output else
                           Path(tempfile.gettempdir())/'algofarm-unexported-runs'/uuid4().hex)
            current = _active.get()
            delegated_replay = current and current.journal['record']['kind'] == 'replay' and kind == 'validation'
            if arguments.get('dry_run') or delegated_replay or (current and current.destination == destination):
                return function(*args, **kwargs)
            if destination.exists():
                raise FileExistsError(destination)
            publication = Publication(kind, destination, _snapshot(arguments), retain_output=retain_output)
            token = _active.set(publication)
            try:
                result = function(*args, **kwargs)
                if retain_output:
                    publication.finish()
                return result
            except BaseException as error:
                publication.fail(error)
                raise
            finally:
                _active.reset(token)
        return call
    return decorate


def add_commands(actions):
    commands = actions.add_parser('runs', help='Inspect retained backtest publication metadata')
    subcommands = commands.add_subparsers(dest='run_action', required=True)
    listing = subcommands.add_parser('list')
    listing.add_argument('--definition')
    listing.add_argument('--version', type=int)
    listing.add_argument('--status', choices=('running','succeeded','failed'))
    listing.add_argument('--started-after')
    listing.add_argument('--started-before')
    listing.add_argument('--parent-id')
    listing.add_argument('--limit', type=int, default=100)
    showing = subcommands.add_parser('show')
    showing.add_argument('--id', required=True)
    recovery = subcommands.add_parser('reconcile', help='Verify retained exports and retry metadata indexing only')
    recovery.add_argument('--receipt', required=True)


def _receipt(path):
    journal = json.loads(Path(path).read_text())
    if journal['schema'] != 'backtest-index-receipt-v1':
        raise ValueError('Unsupported backtest indexing receipt')
    record = journal['record']
    snapshot = Path(record['snapshot_uri'])
    if (digest(snapshot) != record['resolved_input_sha256'] or
            json.loads(snapshot.read_text()) != record['snapshot']):
        raise ValueError('Frozen run snapshot checksum mismatch')
    if Path(path).name != record['run_id']+'.json':
        raise ValueError('Run receipt identity mismatch')
    return journal


def reconcile(path, *, children=True):
    """Recover indexing from sealed outputs; no account or report is regenerated."""
    path = Path(path).resolve()
    journal = _receipt(path)
    record = journal['record']
    directory = Path(record['artifact_uri']) if record['artifact_uri'] is not None else None
    sealed = directory is not None and (directory/'manifest.json').is_file() and (directory/'manifest.sha256').is_file()
    if sealed:
        manifest, sha = _verify(directory)
        _verify_inputs(record, directory, manifest)
        summary = _summary(directory, record['kind'])
        if record['manifest_sha256'] is not None and record['manifest_sha256'] != sha:
            raise ValueError('Run seal differs from retained execution receipt')
        if record['summary'] is not None and record['summary'] != summary:
            raise ValueError('Run summary differs from canonical report')
        if record['code_id'] is not None and record['code_id'] != manifest.get('code_id'):
            raise ValueError('Run code identity differs from frozen execution')
        can_publish = True
        if record['parent_receipt'] is not None:
            parent = reconcile(record['parent_receipt'], children=False)
            can_publish = parent['record']['publication_status'] == 'published'
        if record['publication_status'] != 'published' and can_publish:
            decoded = decode(summary)
            failed = any(row.get('status') == 'failed' for row in decoded.get('folds', decoded.get('cases', [])))
            failed = failed or decoded.get('continuous',{}).get('status') == 'failed'
            record.update(execution_status='failed' if failed else 'succeeded', publication_status='published',
                finished_at=record['finished_at'] or _now(), data_id=manifest.get('data_id'),
                code_id=manifest.get('code_id'), summary=summary, manifest_sha256=sha,
                artifacts=manifest['files'], retained_uri=str(directory), error=None, revision=record['revision']+1)
    elif record['publication_status'] == 'published':
        raise ValueError('Published run artifacts are unavailable or incomplete')
    elif record['publication_status'] == 'failed' and record['parent_receipt'] is not None:
        parent = reconcile(record['parent_receipt'], children=False)['record']
        if parent['publication_status']=='published' and journal.get('retained_relative') is not None:
            moved = (directory/journal['retained_relative']).resolve()
            if moved.is_relative_to(Path(parent['artifact_uri'])) and moved.exists() and str(moved)!=record['retained_uri']:
                record.update(retained_uri=str(moved),revision=record['revision']+1)
    _index(journal, path)
    if children:
        for child in journal.get('children', []):
            reconcile(child)
    return journal


def command(args):
    if args.run_action == 'reconcile':
        return reconcile(args.receipt)
    from .definitions import repository
    repo = repository()
    try:
        query = (BacktestRunQuery(args.id) if args.run_action == 'show' else
                 BacktestRunQuery(definition=args.definition, version=args.version, status=args.status,
                    started_after=args.started_after, started_before=args.started_before,
                    parent_id=args.parent_id, limit=args.limit))
        return repo.query(query)
    finally:
        repo.sql_alchemy_client_manager.engine.dispose()
