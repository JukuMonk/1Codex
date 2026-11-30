"""Run one bundled 1C XML tool from the current project directory."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile


VENDOR = Path(__file__).resolve().parent / 'vendor' / 'shirokov'
WARNING = re.compile(r'\bwarn(?:ing)?\b|предупрежден|внимание|не проверен|not checked|skipped', re.I)


def emit(value):
    print(json.dumps(value, ensure_ascii=False))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    raw = bool(argv and argv[0] == '--raw')
    if raw:
        argv.pop(0)
    action = argv.pop(0) if argv else 'list'
    if action in ('-h', '--help'):
        action = 'help'
    commands = json.loads((VENDOR / 'catalog.json').read_text('utf-8'))['commands']
    if action == 'draft' or (action == 'help' and argv == ['draft']):
        from object_draft import build
        emit(build(['--help'] if action == 'help' else argv, VENDOR, commands))
        return 0
    if action in ('list', 'help'):
        with ZipFile(VENDOR / 'guides.zip') as archive:
            guides = sorted(p.split('/')[0] for p in archive.namelist() if p.endswith('/SKILL.md'))
            if action == 'list':
                prefix = argv[0] if argv else ''
                emit({'commands': [n for n in sorted([*commands, 'draft']) if n.startswith(prefix)],
                      'guides_only': [n for n in guides if n not in commands and n.startswith(prefix)]})
                return 0
            if not argv:
                print('xml_tool.py list [prefix] | help NAME [reference/path.md] | [--raw] NAME [arguments]')
                return 0
            name = argv[0]
            entry = name + '/' + (argv[1] if len(argv) > 1 else 'SKILL.md')
            if name not in guides or entry not in archive.namelist():
                emit({'error': 'Unknown guide', 'available': [p for p in archive.namelist() if p.startswith(name + '/')]})
                return 2
            print(archive.read(entry).decode('utf-8-sig'))
            return 0
    if action not in commands:
        emit({'error': 'Unknown command', 'command': action})
        return 2
    script = VENDOR / commands[action]
    cli = ['node', str(script)] if script.suffix == '.mjs' else [sys.executable, '-X', 'utf8', str(script)]
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    # Preserve data, previews, operational output and machine-readable inspection results.
    compact = action.endswith(('-compile', '-edit', '-init', '-validate', '-add', '-remove'))
    if raw or not compact or any(a.lower() in ('-h', '--help', '-dryrun', '-detailed', '-whatif') for a in argv):
        return subprocess.call(cli + argv, env=env)
    result = subprocess.run(cli + argv, env=env, capture_output=True, encoding='utf-8', errors='replace')
    output = (result.stdout + '\n' + result.stderr).strip()
    response = {'tool': action, 'exit_code': result.returncode}
    if result.returncode:
        response['diagnostics'] = output
    else:
        warnings = []
        in_warning = False
        for line in output.splitlines():
            stripped = line.strip()
            if WARNING.search(line) or stripped.startswith(('⚠', '! ')):
                warnings.append(stripped)
                in_warning = True
            elif in_warning and stripped.startswith(('- ', '• ', '* ')):
                warnings.append(stripped)
            else:
                in_warning = False
        if warnings:
            response['warnings'] = warnings
    emit(response)
    return result.returncode


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    try:
        sys.exit(main())
    except (OSError, ValueError) as exc:
        emit({'error': str(exc)})
        sys.exit(2)
