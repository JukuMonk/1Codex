"""Project acceptance hooks and retries on a private pre-test file-base fixture."""
from contextlib import closing, redirect_stdout
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from workflow.source_guard import ReadLease, fingerprint, manifest
from workflow.verification import SignedStore, contained, digest


@dataclass(frozen=True)
class Case:
    name: str
    kind: str
    path: Path


def cases(cfg):
    project = Path(cfg['_project'])
    result = []
    if cfg.get('com_test'):
        result.append(Case('com', 'com', project / cfg['com_test']))
    if cfg.get('ui_scenario'):
        result.append(Case('ui', 'ui', project / cfg['ui_scenario']))
    rows = cfg.get('test_cases', [])
    if not isinstance(rows, list):
        raise ValueError('test_cases must be a list')
    for row in rows:
        if (not isinstance(row, dict) or row.get('kind') not in ('com', 'ui')
                or not isinstance(row.get('id'), str) or not re.fullmatch(r'[\w-]{1,60}', row['id'])
                or not isinstance(row.get('path'), str) or not row['path'].strip()):
            raise ValueError('test_cases requires id, kind (com/ui) and path')
        result.append(Case('case-' + row['id'], row['kind'], project / row['path']))
    if len({c.name.casefold() for c in result}) != len(result):
        raise ValueError('Duplicate test case id')
    return result


def run_case(cfg, case, ib, folder, artifact=None):
    log = folder / (case.name + '.log')
    if case.kind == 'com':
        with log.open('w', encoding='utf-8') as stream:
            try:
                return subprocess.run([sys.executable, str(case.path)], env={**os.environ,
                    'ONECODEX_TEST_IB': str(ib), 'ONECODEX_COM_PROGID': cfg.get('com') or 'V83.COMConnector',
                    'ONECODEX_ARTIFACT': str(artifact or ''), 'PYTHONUTF8': '1'},
                    stdout=stream, stderr=subprocess.STDOUT, timeout=cfg.get('timeout', 300)).returncode
            except subprocess.TimeoutExpired as exc:
                print(exc, file=stream)
                return 124
    import ui_test
    options = {'manager': cfg['manager_source']} if cfg.get('manager_source') else {}
    with log.open('w', encoding='utf-8') as stream, redirect_stdout(stream):
        return ui_test.run(str(case.path), str(ib), str(Path(cfg['v8']).parent),
            user=cfg.get('test_usr', ''), work=str(folder / case.name), port=cfg.get('ui_port', 48133),
            printwindow=cfg.get('ui_printwindow', False), **options)


def hash_stream(source, target=None):
    sha = hashlib.sha256()
    while block := source.read(1024 * 1024):
        sha.update(block)
        if target is not None:
            target.write(block)
    return sha.hexdigest()


def hash_file(path):
    with path.open('rb') as stream:
        return hash_stream(stream)


def database_image(ib, destination=None):
    # On the supported Windows file platform, deny writers throughout this read.
    with closing(ReadLease(ib, ['1Cv8.1CD'])), (ib / '1Cv8.1CD').open('rb') as source:
        if destination is None:
            return hash_stream(source)
        with destination.open('xb') as target:
            return hash_stream(source, target)


def retry_context(cfg, case):
    tools = Path(__file__).resolve().parent
    binaries = Path(cfg['v8']).parent
    inputs = [tools / 'project_cli.py', Path(__file__), tools / 'designer_lib.py', Path(cfg['v8'])]
    inputs += [p for p in (binaries/'1cv8c.exe', binaries/'comcntr.dll', binaries/'core83.dll') if p.is_file()]
    inputs += [other.path for other in cases(cfg) if other.name != case.name]
    project = Path(cfg['_project'])
    deps = cfg.get('retry_inputs')
    if not isinstance(deps, list) or not all(isinstance(p, str) and p for p in deps):
        raise ValueError('Declare every additional test input in retry_inputs (use [] if none)')
    for rel in deps:
        inputs.append(contained(project, rel))
    baseline = Path(cfg.get('lint_baseline') or (Path(cfg['dump']).parent/'lint_baseline.txt'))
    if baseline.is_file():
        inputs.append(baseline)
    files = {str(p.resolve()): hash_file(p) for p in inputs}
    if case.kind == 'ui':
        import ui_test
        files['ui_runner'] = hash_file(Path(ui_test.__file__))
        for name in ('test_manager.py', 'test_manager_dialog.ps1'):
            files[name] = hash_file(tools / name)
        files['manager'] = fingerprint(manifest(Path(cfg.get('manager_source') or ui_test.МЕНЕДЖЕР)))
    return digest([cfg, sys.version, sys.executable, os.getcwd(), files])


def ticket_store(cfg, run_id):
    if not re.fullmatch(r'\d{8}_\d{6}_[a-f0-9]{10}', run_id):
        raise ValueError('Expected the failed test run_id')
    return SignedStore(cfg['_project'], 'retry-' + run_id + '.json')


def record_failure(cfg, run, case, fixture_hash, context, artifact):
    if retry_context(cfg, case) != context:
        raise ValueError('Test dependencies changed during the initial run')
    evidence = {p.name: hash_file(p) for p in run.folder.glob('*.log')}
    for name in ('comparison.json', 'static.json'):
        evidence[name] = hash_file(run.folder / name)
    if artifact is not None:
        evidence[artifact.name] = hash_file(artifact)
    ticket_store(cfg, run.id).write({
        'case': case.name, 'context': context, 'source': fingerprint(run.baseline),
        'target': database_image(Path(cfg['test_ib'])), 'fixture': fixture_hash,
        'exported': fingerprint(manifest(run.folder/'exported')),
        'evidence': evidence, 'artifact': artifact.name if artifact is not None else None,
    })


def retry(cfg, run_id):
    ticket = ticket_store(cfg, run_id).read()
    if not ticket:
        raise ValueError('No verified failed-test fixture for this run; run test in full')
    runs = Path(cfg['work']) / 'runs'
    original = contained(runs, run_id)
    record = json.loads((original/'run.json').read_text(encoding='utf-8'))
    all_cases = cases(cfg)
    case = next((c for c in all_cases if c.name == ticket['case']), None)
    stages = record['stages']
    if (case is None or record.get('status') != 'failed' or record.get('operation') not in ('test','release')
            or not stages or (stages[-1]['name'], stages[-1]['status']) != (case.name, 'failed')
            or not any(s['name'] == 'compare' and s['status'] == 'succeeded' for s in stages)):
        raise ValueError('No completed platform comparison followed by the recorded failed test')
    def verify():
        if (retry_context(cfg, case) != ticket['context']
                or fingerprint(manifest(Path(cfg['dump']))) != ticket['source']
                or database_image(Path(cfg['test_ib'])) != ticket['target']):
            raise ValueError('Source, profile, dependencies or target IB changed; run test in full')
        if (fingerprint(manifest(original/'exported')) != ticket['exported']
                or any(hash_file(contained(original, name)) != value for name, value in ticket['evidence'].items())):
            raise ValueError('Original test evidence changed; run test in full')
    verify()
    entry_hash = hash_file(case.path)
    attempt = Path(tempfile.mkdtemp(prefix='retry-', dir=runs))
    ib = attempt/'ib'
    ib.mkdir()
    with contained(original, 'pre-test.1CD').open('rb') as source, (ib/'1Cv8.1CD').open('xb') as target:
        if hash_stream(source, target) != ticket['fixture']:
            raise ValueError('Test fixture changed; run test in full')
    artifact = contained(original, ticket['artifact']) if ticket['artifact'] else None
    code = run_case(cfg, case, ib, attempt, artifact)
    verify()
    if hash_file(case.path) != entry_hash:
        raise ValueError('Test script changed during retry')
    result = {'status': 'failed' if code else 'ok', 'scope': 'single-test', 'exit_code': code,
              'original_run': run_id, 'performed': [case.name], 'artifacts': str(attempt),
              'remaining': [s.name for s in all_cases[all_cases.index(case)+1:]],
              'test_sha256': entry_hash}
    (attempt/'result.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    return result
