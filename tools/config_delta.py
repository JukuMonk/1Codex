"""Select loadable files against a dump of the actual target, and isolate the load tree."""
from pathlib import Path
import shutil
import subprocess
import tempfile
from workflow.source_guard import cosmetic_equivalent

ANCILLARY = {'ConfigDumpInfo.xml', 'AGENTS.md', '.gitignore', '.accepted'}


def names(folder):
    root = Path(folder)
    return {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()
            and '.git' not in p.relative_to(root).parts and p.relative_to(root).as_posix() not in ANCILLARY}


def relative(folder, value):
    path = Path(value)
    if not value or path.anchor or '..' in path.parts or not path.parts or path.as_posix() in ANCILLARY:
        raise ValueError('Expected a loadable path relative to dump: ' + str(value))
    if not (folder / path).resolve().is_relative_to(folder.resolve()):
        raise ValueError('Path escapes dump: ' + str(value))
    return path.as_posix()


def git_paths(source, revision):
    """Git selects candidates only. The target dump still determines actual changes."""
    def read(*args):
        result = subprocess.run(['git', '-C', str(source), *args], capture_output=True)
        if result.returncode:
            raise ValueError(result.stderr.decode('utf-8', errors='replace').strip())
        return result.stdout.decode('utf-8').split('\0')
    if not revision or revision.startswith('-'):
        raise ValueError('Invalid Git base revision')
    return sorted(set(filter(None, read('diff', '--relative', '--no-renames', '--name-only', '-z', revision, '--', '.') +
                                   read('ls-files', '--others', '--exclude-standard', '-z', '--', '.'))))


def verify_git_base(source, revision, target, selected):
    """Check three-way preimages before copying Git-selected changes to this IB."""
    def git(*args, data=None):
        result = subprocess.run(['git', '-C', str(source), *args], input=data, capture_output=True)
        if result.returncode:
            raise ValueError(result.stderr.decode('utf-8', errors='replace').strip())
        return result.stdout
    blobs = {}
    for entry in git('ls-tree','-r','-z',revision,'--','.').split(b'\0'):
        if entry:
            meta, name = entry.split(b'\t',1)
            blobs[name.decode('utf-8')] = meta.split()[2]
    requests = [(name, blobs[name]) for name in sorted(selected) if name in blobs]
    payload = git('cat-file','--batch', data=b''.join(oid+b'\n' for _,oid in requests))
    cursor = 0
    with tempfile.TemporaryDirectory(prefix='1codex-git-') as temp:
        for name in sorted(selected):
            actual, desired = target/name, source/name
            already_applied = not actual.exists() and not desired.exists() or (
                actual.is_file() and desired.is_file() and cosmetic_equivalent(actual, desired))
            same_base = not actual.exists() and name not in blobs
            if name in blobs:
                stop = payload.index(b'\n', cursor)
                oid, kind, size = payload[cursor:stop].split()
                if oid != blobs[name] or kind != b'blob':
                    raise ValueError('Expected a Git file: ' + name)
                cursor = stop+1
                old = Path(temp)/('before'+Path(name).suffix)
                old.write_bytes(payload[cursor:cursor+int(size)])
                cursor += int(size)+1
                same_base = actual.is_file() and cosmetic_equivalent(old, actual)
            if not (same_base or already_applied):
                raise ValueError('Git base differs from the target IB: ' + name)


def owner(name, available):
    """Nearest surviving metadata owner, e.g. a form, document or configuration."""
    for part in Path(name).parents:
        candidate = part.as_posix() + '.xml'
        if candidate in available:
            return candidate
    if 'Configuration.xml' in available:
        return 'Configuration.xml'
    raise ValueError('No surviving owner for ' + name)


def plan(source, base, selection):
    source, base = Path(source), Path(base)
    old, new = names(base), names(source)
    if selection == 'auto':
        candidates = old | new
    else:
        candidates = {relative(source, name) for name in selection}
    missing = candidates - (old | new)
    if missing:
        raise ValueError('File absent in both trees: ' + ', '.join(sorted(missing)))
    dropped = sorted((old - new) & candidates)
    changed = sorted(name for name in new & candidates if name not in old or
                     not cosmetic_equivalent(source / name, base / name))
    if any(Path(n).name == 'ParentConfigurations.bin' for n in changed + dropped):
        raise ValueError('Support-state binary requires the support workflow')
    if 'Configuration.xml' in dropped:
        raise ValueError('Cannot remove the configuration root')
    effective = set(changed)
    for name in dropped:
        parent = owner(name, (old - set(dropped)) | set(changed))
        # Load unchanged owners from the target, never an unselected edited working copy.
        effective.add(parent)
    return {'changed': changed, 'deleted': dropped, 'load_files': sorted(effective)}


def overlay(base, source, result, delta):
    """Materialize only authorized differences; everything else comes from the target IB."""
    base, source, result = Path(base), Path(source), Path(result)
    dropped = set(delta['deleted'])
    def ignore(directory, entries):
        prefix = Path(directory).relative_to(base)
        return [entry for entry in entries if (prefix / entry).as_posix() in dropped]
    shutil.copytree(base, result, ignore=ignore)
    for name in delta['changed']:
        dest = result / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, dest)


def write_list(folder, paths, output):
    Path(output).write_text('\n'.join(str(Path(folder).resolve() / name) for name in paths),
                            encoding='utf-8-sig')
