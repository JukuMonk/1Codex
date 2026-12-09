import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import test_manager


class ManagerFileTests(unittest.TestCase):
    def test_hash_matches_exact_bytes_and_blocks_modification(self):
        with tempfile.TemporaryDirectory() as folder:
            epf = Path(folder)/'Менеджер.epf'
            epf.write_bytes(b'approved build')
            expected = test_manager.file_hash(epf)
            with test_manager.locked_epf(epf, expected.upper()) as (path, actual):
                self.assertEqual((path, actual), (epf.resolve(), expected))
                if os.name == 'nt':
                    with self.assertRaises(PermissionError):
                        epf.write_bytes(b'changed')
            epf.write_bytes(b'changed')
            with self.assertRaises(ValueError), test_manager.locked_epf(epf, expected):
                self.fail('Changed file accepted')

    def test_existing_manager_database_is_never_reinitialized(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(test_manager.subprocess, 'run') as command, self.assertRaises(FileExistsError):
                test_manager.empty_manager('1cv8.exe', Path(folder))
            command.assert_not_called()
