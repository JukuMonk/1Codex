"""Watch a Designer XML configuration and report fresh EDT markers after each edit."""
import argparse
from collections import Counter
from itertools import islice
import json
import math
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
import tempfile
from threading import Thread
import time

from edt_mirror import Mirror
from edt_validate import marker_rows, summarize
from workflow.source_guard import GuardError, fingerprint, manifest


class EdtShell:
    """One interactive command at a time. EDT may drop input queued ahead of its prompt."""
    prompt = b'1C:EDT> '

    def __init__(self, cli, workspace, cwd, timeout):
        self.timeout = timeout
        self.chunks = Queue()
        self.log = workspace / 'edt.log'
        self.process = subprocess.Popen(
            [str(cli), '-data', str(workspace), '-nl', 'en', '-timeout', str(timeout)],
            cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            with self.log.open('wb') as log:
                while chunk := os.read(self.process.stdout.fileno(), 8192):
                    log.write(chunk)
                    log.flush()
                    self.chunks.put(chunk)
        finally:
            self.chunks.put(None)

    def wait_prompt(self):
        deadline = time.monotonic() + self.timeout
        reply = bytearray()
        while not reply.endswith(self.prompt):
            try:
                chunk = self.chunks.get(timeout=max(0, deadline - time.monotonic()))
            except Empty:
                raise TimeoutError(f'EDT command timed out; see {self.log}') from None
            if chunk is None:
                raise OSError(f'EDT session ended unexpectedly; see {self.log}')
            reply.extend(chunk)
        return reply[:-len(self.prompt)].strip()

    def command(self, command):
        self.process.stdin.write((command + '\n').encode('ascii'))
        self.process.stdin.flush()
        # These three commands complete silently on the supported English CLI.
        # An error message followed by a prompt must never authorize the next step.
        if self.wait_prompt():
            raise ValueError(f'Unexpected EDT response to {command.split()[0]}; see {self.log}')

    def close(self):
        try:
            if self.process.poll() is None:
                self.process.stdin.write(b'exit --yes\n')
                self.process.stdin.flush()
        except OSError:
            pass
        finally:
            try:
                self.process.stdin.close()
            except OSError:
                pass
        try:
            self.process.wait(timeout=25)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                # EDT on Windows starts a child JVM in 1cedtc.exe.
                subprocess.run(['taskkill', '/PID', str(self.process.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                self.process.kill()
            self.process.wait(timeout=10)
        self.reader.join(timeout=5)
        self.process.stdout.close()


def file_stamps(source):
    result = {}
    for path in source.rglob('*'):
        if path.is_file():
            stat = path.stat()
            result[path] = stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
    return result


def changes(difference):
    return {'total': sum(difference.values()), 'items': [
        dict(severity=severity, rule=rule, object=obj, location=location, message=message)
        for severity, _, _, rule, obj, location, message in islice(difference.elements(), 10)]}


def watch(source, cli, work, interval, timeout, stop_file, fail_on):
    if not (source / 'Configuration.xml').is_file() or not cli.is_file():
        raise ValueError('Expected Designer configuration XML and an installed 1cedtcli')
    if work.is_relative_to(source) or timeout <= 0 or not math.isfinite(interval) or interval <= 0:
        raise ValueError('Use a work directory outside the XML tree and positive timeouts')
    work.mkdir(parents=True, exist_ok=True)
    session = Path(tempfile.mkdtemp(prefix='edt-watch-', dir=work))
    mirror = Mirror(session, source, cli)
    shell = previous = stamps = previous_markers = None
    hash_due = 0
    try:
        while not (stop_file and stop_file.exists()):
            if shell and shell.process.poll() is not None:
                raise OSError(f'EDT session terminated; see {shell.log}')
            current = file_stamps(source)
            if current != stamps or time.monotonic() >= hash_due:
                inputs = manifest(source)
                stamps = current
                # Catch edits that preserve all timestamps; idle polls only read file stats.
                hash_due = time.monotonic() + 15
                if inputs != previous:
                    started = time.perf_counter()
                    run = Path(tempfile.mkdtemp(prefix='rev-', dir=session))
                    prepared = mirror.prepare(inputs) if shell else None
                    modules = None
                    if prepared is None:
                        if shell:
                            shell.close()
                            shell = None
                        workspace = mirror.create()
                        shutil.copytree(source, run/'input')
                        if manifest(run/'input') != inputs:
                            stamps = None
                            continue
                        shell = EdtShell(cli, workspace, session, timeout)
                        shell.wait_prompt()
                        shell.command(f'import --configuration-files {run.name}/input --project-name Audit --build true')
                        route = 'xml-import'
                        changed = None
                    else:
                        workspace, modules, changed = prepared
                        # A bare validate returns stale markers after external file edits.
                        shell.command('build --yes [Audit]')
                        route = 'resident-build'
                    shell.command(f'validate --project-name-list Audit --file {run.name}/markers.tsv')
                    current_markers = Counter(marker_rows(run/'markers.tsv'))
                    counts, errors = summarize(current_markers.elements(), fail_on)
                    mirror.remember(workspace, inputs, run/'input', modules)
                    if manifest(source) != inputs:
                        previous = None
                        stamps = None
                        continue
                    previous = inputs
                    result = dict(gate='edt', status='failed' if errors else 'ok',
                                  exit_code=int(bool(errors)), source_sha256=fingerprint(inputs),
                                  route=route, updated_modules=changed, pid=shell.process.pid,
                                  seconds=round(time.perf_counter()-started, 3), counts=dict(counts),
                                  errors=errors, artifacts=str(run), log=str(shell.log))
                    if previous_markers is not None:
                        result['added'] = changes(current_markers - previous_markers)
                        result['resolved'] = changes(previous_markers - current_markers)
                    previous_markers = current_markers
                    pending = session/'latest.tmp'
                    pending.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
                    os.replace(pending, session/'latest.json')
                    yield result
            time.sleep(interval)
    finally:
        if shell:
            shell.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dump', type=Path)
    parser.add_argument('--cli', required=True, type=Path)
    parser.add_argument('--work', required=True, type=Path)
    parser.add_argument('--interval', type=float, default=0.5, help='Seconds between file checks')
    parser.add_argument('--timeout', type=int, default=300)
    parser.add_argument('--stop-file', type=Path, help='Exit when this file exists (or press Ctrl+C)')
    parser.add_argument('--fail-on', action='append', default=[])
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        for report in watch(args.dump.resolve(), args.cli.resolve(), args.work.resolve(),
                            args.interval, args.timeout, args.stop_file, {'Configuration error', *args.fail_on}):
            print(json.dumps(report, ensure_ascii=False), flush=True)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, GuardError, subprocess.TimeoutExpired) as exc:
        print(json.dumps(dict(gate='edt', status='failed', exit_code=2, error=str(exc)), ensure_ascii=False), flush=True)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
