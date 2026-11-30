"""Low-cost stable root checks and optional batch validation of document metadata."""
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

from xml_tool import VENDOR

# Stable property domains from cf-validate, revision listed in vendor/shirokov/catalog.json (MIT).
# Format-dependent compatibility versions are handled by the full cf-validate command.
DOMAINS = {
    'DefaultRunMode': ('ManagedApplication', 'OrdinaryApplication', 'Auto'),
    'ScriptVariant': ('Russian', 'English'),
    'DataLockControlMode': ('Automatic', 'Managed', 'AutomaticAndManaged'),
    'ObjectAutonumerationMode': ('NotAutoFree', 'AutoFree'),
    'ModalityUseMode': ('DontUse', 'Use', 'UseWithWarnings'),
    'SynchronousPlatformExtensionAndAddInCallUseMode': ('DontUse', 'Use', 'UseWithWarnings'),
}


def root_findings(root):
    file = root / 'Configuration.xml'
    if not file.exists():
        return []
    properties = ET.parse(file).find('{*}Configuration/{*}Properties')
    if properties is None:
        return []
    errors = []
    for key, allowed in DOMAINS.items():
        value = properties.findtext('{*}' + key)
        if value and value not in allowed:
            errors.append(f'Configuration.xml — {key}={value!r}, допустимо {", ".join(allowed)}')
    return errors


def document_findings(root, files):
    candidates = sorted({p for p in files if p.parent == root / 'Documents' and p.suffix.lower() == '.xml' and p.is_file()})
    errors = []
    script = VENDOR / '.codex/skills/meta-validate/scripts/meta-validate.py'
    # Run from the document folder so even deep project paths fit Windows' command line.
    groups = []
    group = []
    length = 0
    for file in candidates:
        if length + len(file.name) > 16000:
            groups.append(group)
            group, length = [], 0
        group.append(file.name)
        length += len(file.name) + 1
    if group:
        groups.append(group)
    for names in groups:
        result = subprocess.run([sys.executable, '-X', 'utf8', str(script), '-ObjectPath', '|'.join(names)],
                                cwd=root / 'Documents', capture_output=True, encoding='utf-8', errors='replace')
        if result.returncode:
            lines = (result.stdout + '\n' + result.stderr).splitlines()
            problems = []
            owner = names[0] if len(names) == 1 else 'Documents'
            for line in lines:
                if line.startswith('=== Validation: Document.') and line.endswith(' ==='):
                    owner = 'Documents/' + line[len('=== Validation: Document.'):-4] + '.xml'
                elif '[ERROR]' in line or 'FAILED' in line or 'Error:' in line:
                    problems.append(owner + ' — ' + line)
            errors.extend('meta-validate — ' + line for line in (problems or lines[-4:] or ['нет диагностики']))
    return errors
