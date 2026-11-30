"""Reuse only a tool-owned EDT project whose conversion inputs are still known."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from workflow.source_guard import GuardError, fingerprint, manifest


def installation_id(cli):
    """The Eclipse product build and resolved plug-in configuration affect conversion."""
    home = cli.parent
    paths = [cli, home/'configuration/config.ini',
             home/'configuration/org.eclipse.equinox.simpleconfigurator/bundles.info']
    try:
        files = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    except OSError:
        return None
    return fingerprint(files)


def module_target(relative):
    parts = Path(relative).parts
    if len(parts) == 4 and parts[2] == 'Ext' and parts[3].endswith('Module.bsl'):
        return Path('src', parts[0], parts[1], parts[3])
    if len(parts) == 7 and parts[2] == 'Forms' and parts[4:] == ('Ext', 'Form', 'Module.bsl'):
        return Path('src', *parts[:4], 'Module.bsl')
    return None


def module_bytes(raw):
    data = raw.removeprefix(b'\xef\xbb\xbf')
    if not data.decode('utf-8').strip():
        raise ValueError('Empty module needs a native import')
    return data


class Mirror:
    def __init__(self, work, source, cli):
        # A Windows temporary directory can have both a short and a long path.
        work, source, cli = (Path(path).resolve() for path in (work, source, cli))
        project = hashlib.sha256(os.path.normcase(str(source)).encode()).hexdigest()[:24]
        self.folder = work/('.edt-mirror-'+project)
        self.state_file = self.folder/'state.json'
        self.environment = installation_id(cli)
        self.source = source

    def prepare(self, inputs):
        """Return an up-to-date workspace or None for a full import in a new one."""
        if self.environment is None:
            return None
        try:
            state = json.loads(self.state_file.read_text(encoding='utf-8'))
            if (state['schema'] != 1 or state['environment'] != self.environment
                    or state['source'] != str(self.source) or set(state['inputs']) != set(inputs)
                    or not re.fullmatch(r'g-[a-z0-9_]+', state['generation'])):
                return None
            workspace = self.folder/state['generation']
            project = workspace/'Audit'
            if not (workspace/'.metadata').is_dir() or not (project/'.project').is_file():
                return None
            changes = [rel for rel, digest in inputs.items() if state['inputs'][rel] != digest]
            if any(rel not in state['modules'] for rel in changes):
                return None
            if fingerprint(manifest(project)) != state['project_hash']:
                return None
            edits = {}
            for rel in changes:
                target = module_target(rel)
                raw = (self.source/rel).read_bytes()
                if target is None or hashlib.sha256(raw).hexdigest() != inputs[rel]:
                    return None
                edits[project/target] = module_bytes(raw)
        except (OSError, ValueError, KeyError, TypeError, GuardError):
            return None
        # An interrupted refresh cannot authorize the next reuse.
        self.state_file.unlink()
        for target, data in edits.items():
            target.write_bytes(data)
        return workspace, state['modules'], len(edits)

    def create(self):
        self.folder.mkdir(parents=True,exist_ok=True)
        return Path(tempfile.mkdtemp(prefix='g-',dir=self.folder))

    def remember(self, workspace, inputs, snapshot=None, modules=None):
        if self.environment is None:
            return
        project = workspace/'Audit'
        if modules is None:
            modules = []
            for rel in inputs:
                target = module_target(rel)
                if target is None or not (project/target).is_file():
                    continue
                # Admit this layout only if the real converter preserved the module bytes.
                try:
                    data = module_bytes((snapshot/rel).read_bytes())
                except ValueError:
                    continue
                if (project/target).read_bytes() == data:
                    modules.append(rel)
        state = {'schema':1, 'source':str(self.source), 'environment':self.environment,
                 'generation':workspace.name, 'inputs':inputs, 'modules':modules,
                 'project_hash':fingerprint(manifest(project))}
        pending = self.state_file.with_suffix('.tmp')
        pending.write_text(json.dumps(state,ensure_ascii=False),encoding='utf-8')
        os.replace(pending,self.state_file)
