"""Save a bounded handoff for one task and recheck its selected inputs on resume."""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import sys
import tempfile

try:
    from . import task_plan
    from .resource_lock import BaseBusy, base_lease
except ImportError:  # Running the file directly.
    import task_plan
    from resource_lock import BaseBusy, base_lease


LISTS = ('objects', 'decisions', 'done', 'checks', 'open', 'watch')
MAX_CHARS = 6000
MAX_FILES = 32


def _location(project, task):
    root = Path(project).resolve(strict=True)
    if not task_plan.POINT_ID.fullmatch(task):
        raise ValueError('Invalid task ID')
    folder = root / '.platform' / 'context'
    path = folder / f'task-{task}.json'
    if any(p.is_symlink() or p.is_junction() for p in (folder.parent, folder, path)):
        raise ValueError('Linked context paths are not supported')
    return root, path


def _validate(note):
    if not isinstance(note, dict) or set(note) - {'goal', 'next', *LISTS}:
        raise ValueError('Unknown context fields')
    for key in ('goal', 'next'):
        task_plan._text(note.get(key), key)
    for key in LISTS:
        task_plan._strings(note.get(key, []), key)
    if len(note.get('watch', [])) > MAX_FILES or len(json.dumps(note, ensure_ascii=False)) > MAX_CHARS:
        raise ValueError(f'Keep the handoff within {MAX_CHARS} characters and {MAX_FILES} watched files')


def _digest(root, name):
    path = Path(name)
    if PureWindowsPath(name).anchor or '..' in path.parts or ':' in name:
        raise ValueError('Use project-relative paths')
    source = task_plan._inside(root, path)
    if source.is_relative_to(root / '.platform' / 'context') or source != root / path:
        raise ValueError('Cannot watch context files or linked paths')
    if not source.exists():
        return None
    if not source.is_file():
        raise ValueError('Expected a regular file: ' + name)
    with source.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _read(path, task):
    with path.open(encoding='utf-8-sig') as stream:
        data = json.loads(stream.read(65536))
    fields = {'schema_version', 'task', 'generation', 'saved_at', 'note', 'sha256'}
    if (not isinstance(data, dict) or set(data) != fields or data.get('schema_version') != 1
            or data.get('task') != task or type(data.get('generation')) is not int
            or data['generation'] < 1 or not isinstance(data.get('saved_at'), str)):
        raise ValueError('Invalid handoff or wrong task')
    datetime.fromisoformat(data['saved_at'])
    _validate(data.get('note'))
    hashes = data.get('sha256')
    if (not isinstance(hashes, dict) or set(hashes) != set(data['note'].get('watch', []))
            or any(not isinstance(value, str) or len(value) != 64 for value in hashes.values())):
        raise ValueError('Invalid watched file list')
    return data


def save(project, task, note, expect=0):
    """Replace only the generation the caller actually reviewed."""
    root, path = _location(project, task)
    _validate(note)
    hashes = {}
    for name in note.get('watch', []):
        hashes[name] = _digest(root, name)
        if hashes[name] is None:
            raise FileNotFoundError(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with base_lease(root, path):
        current = _read(path, task)['generation'] if path.exists() else 0
        if current != expect:
            raise ValueError('Generation conflict. Restore this task before replacing it.')
        meta = dict(schema_version=1, task=task, generation=current + 1,
                    saved_at=task_plan.timing.stamp())
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as pending:
            temp = Path(pending.name)
        try:
            temp.write_text(json.dumps(dict(**meta, note=note, sha256=hashes),
                                       ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return meta


def restore(project, task):
    """Return task notes as historical data, never as acceptance evidence."""
    root, path = _location(project, task)
    data = _read(path, task)
    hashes = data.pop('sha256')
    changed, missing = [], []
    for name, saved in hashes.items():
        current = _digest(root, name)
        if current is None:
            missing.append(name)
        elif current != saved:
            changed.append(name)
    state = 'unchanged' if hashes else 'untracked'
    if changed or missing:
        state = 'needs_review'
    return dict(status=state, changed=changed, missing=missing, **data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('save', 'restore'):
        cmd = commands.add_parser(name)
        cmd.add_argument('task')
        cmd.add_argument('--project', type=Path, required=True)
        if name == 'save':
            cmd.add_argument('--expect', type=int, default=0)
    args = parser.parse_args()
    try:
        if args.command == 'save':
            note = json.loads(sys.stdin.buffer.read(65536).decode('utf-8-sig'))
            result = save(args.project, args.task, note, args.expect)
        else:
            result = restore(args.project, args.task)
    except (ValueError, OSError, BaseBusy) as exc:
        parser.error(str(exc))
    sys.stdout.reconfigure(encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
