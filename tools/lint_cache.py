"""Optional last-run BSL diagnostics. Only the offline preflight uses this cache."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

import bsl_checks


def checksum(data):
    return hashlib.sha256(data).hexdigest()


class ModuleCache:
    """Bind diagnostics to checker code, runtime, form context and module content."""

    def __init__(self, directory, source):
        directory = Path(directory).resolve()
        if directory.is_relative_to(Path(source).resolve()):
            raise ValueError('Cache directory must be outside the dump')
        self.path = directory / 'bsl-lint-v1.json'
        self.version = checksum(Path(bsl_checks.__file__).read_bytes()) + ':' + sys.version
        self.previous = {}
        self.current = {}
        self.hits = 0
        self.analyzed = 0
        self.warning = None
        try:
            envelope = json.loads(self.path.read_bytes())
            data = envelope['records']
            if envelope['version'] == self.version and checksum(data.encode()) == envelope['sha256']:
                records = json.loads(data)
                if isinstance(records, dict):
                    self.previous = records
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.warning = 'Cache unreadable; diagnostics recomputed'

    def check(self, relative, text, form):
        key = checksum(text.encode('utf-8')) + (':form' if form else ':module')
        record = self.previous.get(relative)
        if (isinstance(record, list) and len(record) == 2 and record[0] == key
                and isinstance(record[1], list) and all(isinstance(s, str) for s in record[1])):
            self.hits += 1
        else:
            record = [key, list(bsl_checks.check_bsl(text, is_form_module=form))]
            self.analyzed += 1
        self.current[relative] = record
        return record[1]

    def save(self):
        if self.current == self.previous:
            return
        temp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            records = json.dumps(self.current, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.lint-', delete=False) as stream:
                temp = Path(stream.name)
                json.dump({'version': self.version, 'sha256': checksum(records.encode()), 'records': records},
                          stream, ensure_ascii=False)
            os.replace(temp, self.path)
        except OSError:
            self.warning = 'Cache write unavailable; results valid for this run'
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
