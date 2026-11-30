"""Interactive EDT must rebuild after an external edit and never reuse old markers."""
from pathlib import Path
from queue import Queue
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import edt_watch


class WatchTests(unittest.TestCase):
    def test_prompt_split_across_reads_and_build_failure(self):
        shell = edt_watch.EdtShell.__new__(edt_watch.EdtShell)
        shell.log = 'edt.log'
        shell.timeout = 2
        shell.chunks = Queue()
        shell.process = Mock()
        for part in [b'1C:', b'EDT> ']:
            shell.chunks.put(part)
        self.assertEqual(shell.wait_prompt(), b'')
        shell.chunks.put(b'Build failed\r\n1C:EDT> ')
        with self.assertRaisesRegex(ValueError, 'build'):
            shell.command('build --yes [Audit]')
        shell.chunks.put(None)
        with self.assertRaises(OSError):
            shell.wait_prompt()

    def test_save_rebuilds_current_model_and_metadata_restarts_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root/'source'
            xml = source/'Configuration.xml'
            module = source/'CommonModules/Test/Ext/Module.bsl'
            module.parent.mkdir(parents=True)
            module.write_bytes(b'original')
            xml.write_text('<meta/>')
            cli = root/'edt'
            cli.touch()
            stop = root/'stop'
            shells = []

            def launch(cli, workspace, session, timeout):
                shell = Mock()
                shell.process.poll.return_value = None
                shell.process.pid = len(shells) + 1
                target = workspace/'Audit/src/CommonModules/Test/Module.bsl'
                shell.model = None
                def command(line):
                    if line.startswith('import '):
                        (workspace/'.metadata').mkdir()
                        target.parent.mkdir(parents=True)
                        (workspace/'Audit/.project').touch()
                        target.write_bytes((session/line.split()[2]/module.relative_to(source)).read_bytes())
                        shell.model = target.read_bytes()
                    elif line.startswith('build '):
                        shell.model = target.read_bytes()
                    elif line.startswith('validate '):
                        # The shell exposes its in-memory model, as the real EDT does.
                        row = 'stamp\tConfiguration error\t\tAudit\t\tTest\tline 1\tbroken\n'
                        (session/line.split()[-1]).write_text(row if shell.model == b'bad' else '', encoding='utf-8')
                shell.command.side_effect = command
                shells.append(shell)
                return shell

            with patch.object(edt_watch, 'EdtShell', side_effect=launch), \
                 patch('edt_mirror.installation_id', return_value='test'):
                stream = edt_watch.watch(source, cli, root/'work', .001, 1, stop, {'Configuration error'})
                try:
                    self.assertEqual(next(stream)['exit_code'], 0)
                    module.write_bytes(b'bad')
                    bad = next(stream)
                    self.assertEqual((bad['route'], bad['exit_code'], bad['pid']), ('resident-build', 1, 1))
                    self.assertEqual(bad['added']['items'][0]['message'], 'broken')
                    module.write_bytes(b'original')
                    fixed = next(stream)
                    self.assertEqual((fixed['errors'], fixed['pid']), ([], 1))
                    self.assertEqual((fixed['resolved']['total'], fixed['added']['total']), (1, 0))
                    self.assertNotEqual(fixed['artifacts'], bad['artifacts'])
                    xml.write_text('<changed/>')
                    result = next(stream)
                    self.assertEqual((result['route'], result['pid']), ('xml-import', 2))
                    shells[0].close.assert_called_once()
                    stop.touch()
                    with self.assertRaises(StopIteration):
                        next(stream)
                    shells[1].close.assert_called_once()
                finally:
                    stream.close()
