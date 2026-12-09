"""Handle only the file-open prompt for a verified manager in an owned 1C process."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
import shutil
from pathlib import Path
import subprocess
import threading

from workflow.source_guard import ReadLease
from workflow.ui_session import stop_owned


VANESSA_SINGLE_SHA256 = {'d14080a8b87cebf907109d5acad6424a28dac644d12e13573315a80134f2ed48'}  # 1.2.043.47


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextmanager
def locked_epf(path, expected):
    path = Path(path).resolve(strict=True)
    if path.suffix.casefold() != '.epf':
        raise ValueError('Expected an EPF for TestManager')
    with closing(ReadLease(path.parent, [path.name])):
        actual = file_hash(path)
        if expected and actual != expected.lower():
            raise ValueError('TestManager EPF differs from the declared SHA-256')
        yield path, actual


@contextmanager
def observe(process, epf, trusted, report):
    """Activate the verified control within the owned manager without moving the desktop pointer."""
    host = shutil.which('pwsh') or Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = Path(__file__).with_name('test_manager_dialog.ps1')
    command = [str(host), '-NoProfile', '-NonInteractive', '-File', str(script),
               '-ManagerId', str(process.pid), '-ExpectedFile', str(epf) if trusted else '']
    watch = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    result = {'pid': process.pid, 'file': str(epf), 'status': 'no-confirmation-needed'}
    def monitor():
        for line in watch.stdout:
            event = line.decode('ascii', errors='replace').strip()
            if event in ('confirmed-exact-epf', 'unrecognized-security-dialog', 'confirmation-did-not-close-dialog'):
                result['status'] = event
                Path(report).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
            elif event and 'detail' not in result:
                result['detail'] = event[:320]
        if watch.wait() and not stopping.is_set():
            if result['status'] not in ('unrecognized-security-dialog', 'confirmation-did-not-close-dialog'):
                result['status'] = 'dialog-observer-failed'
            stop_owned([process])
    stopping = threading.Event()
    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield result
    finally:
        stopping.set()
        stop_owned([watch])
        thread.join(5)
        watch.stdout.close()
        Path(report).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


def empty_manager(v8, folder):
    """Create a fresh, truly empty file IB owned by this invocation."""
    folder = Path(folder)
    folder.mkdir()
    log = folder.parent/'create-manager.log'
    code = subprocess.run(f'"{v8}" CREATEINFOBASE File="{folder}" /DisableStartupDialogs /Out "{log}"',
                          timeout=120).returncode
    if code or not (folder/'1Cv8.1CD').is_file():
        raise RuntimeError(f'Cannot create the empty TestManager IB; see {log}')
    return folder
