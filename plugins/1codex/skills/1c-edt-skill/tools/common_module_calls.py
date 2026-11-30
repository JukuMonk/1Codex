"""Resolve unambiguous direct calls to exports in a standalone Designer configuration."""
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path
import re
from xml.etree import ElementTree as ET


IDENT = r'[^\W\d]\w*'
LITERALS = re.compile(r'//[^\n]*|"(?:[^"]|"")*"|\x27[^\x27\n]*\x27')
DECL = re.compile(r'\b(?:Процедура|Функция|Procedure|Function)\s+(' + IDENT +
                  r')\s*\([^)]*\)\s*(?:Экспорт|Export)\b', re.I)
CALL = re.compile(r'\b(' + IDENT + r')\s*\.\s*(' + IDENT + r')\s*\(')
CONDITIONAL = re.compile(r'^\s*#\s*(?:Если|If|Вставка|Удаление|Insert|Delete)\b', re.I | re.M)


class CommonModuleCalls:
    def __init__(self, root):
        self.root = root
        self.exports = {}
        self.calls = defaultdict(list)
        self.modules = {}
        config = root / 'Configuration.xml'
        if not config.is_file():
            return
        tree = ET.parse(config).getroot()
        obj = tree.find('{*}Configuration')
        if obj is None or obj.find('{*}Properties/{*}ConfigurationExtensionPurpose') is not None:
            return
        children = obj.find('{*}ChildObjects')
        if children is None:
            return
        common_attributes = {n.text.casefold() for n in children.findall('{*}CommonAttribute') if n.text}
        for item in children.findall('{*}CommonModule'):
            name = (item.text or '').strip()
            if re.fullmatch(IDENT, name) and name.casefold() not in common_attributes:
                self.modules[name.casefold()] = Path('CommonModules', name, 'Ext', 'Module.bsl')

    def add(self, path, text):
        if not self.modules:
            return
        code = LITERALS.sub(lambda m: re.sub(r'[^\n]', ' ', m[0]), text)
        if CONDITIONAL.search(code):
            return
        parts = path.parts
        if len(parts) == 4 and self.modules.get(parts[1].casefold()) == path:
            self.exports[parts[1].casefold()] = {m[1].casefold() for m in DECL.finditer(code)}
        # A bare use (including a parameter or assignment) makes the receiver ambiguous.
        shadowed = {}
        newlines = None
        for match in CALL.finditer(code):
            receiver, method = match.groups()
            key = receiver.casefold()
            if key not in self.modules:
                continue
            previous = match.start() - 1
            while previous >= 0 and code[previous].isspace():
                previous -= 1
            if previous >= 0 and code[previous] == '.':
                continue
            if key not in shadowed:
                shadowed[key] = bool(re.search(r'\b' + re.escape(receiver) + r'\b(?!\s*\.)', code, re.I))
            if not shadowed[key]:
                if newlines is None:
                    newlines = [m.start() for m in re.finditer('\n', code)]
                line = bisect_left(newlines, match.start()) + 1
                self.calls[key].append((path, line, receiver, method))

    def findings(self):
        # A form or metadata attribute can also provide the implicit receiver.
        fields = {}
        for key, sites in self.calls.items():
            for path, line, receiver, method in sites:
                if key not in self.exports or method.casefold() in self.exports[key]:
                    continue
                if path not in fields:
                    fields[path] = self._context_names(path)
                if key not in fields[path]:
                    yield f'{path} — строка {line}: в общем модуле «{receiver}» нет экспортного метода «{method}»'

    def _context_names(self, path):
        names = set()
        for parent in path.parents:
            if parent == Path('.'):
                break
            descriptor = self.root / (str(parent) + '.xml')
            if descriptor.is_file():
                for node in ET.parse(descriptor).getroot().iter():
                    if node.tag.rsplit('}', 1)[-1] in ('Attribute', 'TabularSection', 'Dimension', 'Resource'):
                        name = node.get('name') or node.findtext('{*}Properties/{*}Name')
                        if name:
                            names.add(name.casefold())
        return names
