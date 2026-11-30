"""Run the native 1C:EDT validator on a configuration XML dump, in an isolated workspace."""
import argparse
from collections import Counter
from contextlib import nullcontext
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from edt_mirror import Mirror
from workflow.source_guard import GuardError, fingerprint, manifest, project_lock


def marker_rows(path):
    with path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            if not line.strip():
                continue
            cells = line.rstrip('\r\n').split('\t', 7)
            if len(cells) != 8 or not cells[1]:
                raise ValueError('Unexpected EDT TSV row format')
            yield tuple(cells[1:])


def summarize(rows, blocked):
    counts = Counter()
    errors = []
    for severity, _, _, rule, obj, location, message in rows:
        counts[severity] += 1
        if severity in blocked:
            errors.append(dict(object=obj, location=location, message=message, rule=rule))
    return counts, errors


def markers(path, blocked):
    return summarize(marker_rows(path), blocked)


def validate(cli, dump, work, *, fail_on=('Configuration error',), timeout=300, reuse_project=False):
    dump, work, cli = (Path(p).resolve() for p in (dump, work, cli))
    if not (dump/'Configuration.xml').is_file() or not cli.is_file():
        raise ValueError('Expected a configuration XML dump and an installed 1cedtcli executable')
    if work.is_relative_to(dump):
        raise ValueError('Work directory must be outside the dump')
    if timeout <= 0:
        raise ValueError('Timeout must be positive')
    work.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix='edt-', dir=work))
    output = run/'markers.tsv'
    script = run/'validate.1cedtcli'
    result = {'gate': 'edt', 'artifacts': str(run)}
    mirror = Mirror(work, dump, cli) if reuse_project else None
    if mirror and mirror.environment is None:
        result['reuse_reason'] = 'installation-fingerprint-unavailable'
        mirror = None
    started = time.perf_counter()
    try:
        with project_lock(work, mirror.folder) if mirror else nullcontext():
            inputs = manifest(dump) if mirror else None
            prepared = mirror.prepare(inputs) if mirror else None
            commands = []
            modules = None
            if prepared is None:
                workspace = mirror.create() if mirror else run/'workspace'
                shutil.copytree(dump, run/'input')
                if mirror and manifest(run/'input') != inputs:
                    raise GuardError('XML source changed during snapshot preparation')
                commands.append('import --configuration-files input --project-name Audit --build true')
                result['route'] = 'xml-import'
            else:
                workspace, modules, changed = prepared
                result.update(route='reuse-project', updated_modules=changed)
            commands.append('validate --project-name-list Audit --file markers.tsv')
            script.write_text('\n'.join(commands)+'\n', encoding='utf-8')
            args = [str(cli), '-data', str(workspace), '-timeout', str(timeout), '-nl', 'en',
                    '-file', str(script)]
            result['workspace'] = str(workspace)
            with (run/'edt.log').open('wb') as log:
                process = subprocess.run(args, cwd=run, stdout=log, stderr=subprocess.STDOUT, timeout=timeout+60)
            if process.returncode or not output.is_file():
                return dict(result, status='failed', exit_code=2, edt_exit=process.returncode,
                            error='EDT did not complete validation; see edt.log and the workspace log')
            counts, errors = markers(output, set(fail_on))
            if mirror:
                if manifest(dump) != inputs:
                    raise GuardError('XML source changed during EDT validation')
                result['source_sha256'] = fingerprint(inputs)
                mirror.remember(workspace, inputs, run/'input', modules)
        result['seconds'] = round(time.perf_counter() - started, 3)
        return dict(result, status='failed' if errors else 'ok', exit_code=int(bool(errors)),
                    counts=dict(counts), fail_on=list(fail_on), errors=errors)
    except (OSError, ValueError, GuardError, subprocess.TimeoutExpired) as exc:
        return dict(result, status='failed', exit_code=2, error=str(exc))


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dump', type=Path)
    parser.add_argument('--cli', required=True, type=Path)
    parser.add_argument('--work', required=True, type=Path)
    parser.add_argument('--timeout', type=int, default=300)
    parser.add_argument('--reuse-project', action='store_true',
                        help='Reuse the private EDT workspace across BSL edits, with fresh validation each time')
    parser.add_argument('--fail-on', action='append', default=None,
                        help='Additional blocking EDT marker severity (English); repeat as needed')
    args = parser.parse_args()
    try:
        report = validate(args.cli, args.dump, args.work, timeout=args.timeout, reuse_project=args.reuse_project,
                          fail_on=['Configuration error', *(args.fail_on or [])])
    except (OSError, ValueError) as exc:
        report = {'gate':'edt', 'exit_code':2, 'status':'failed', 'error':str(exc)}
    print(json.dumps(report, ensure_ascii=False))
    return report['exit_code']


if __name__ == '__main__':
    sys.exit(main())
