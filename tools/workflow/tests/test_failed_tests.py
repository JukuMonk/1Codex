import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from designer_diagnostics import diagnose
import project_tests as tests
from workflow.source_guard import manifest


class DesignerDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.log = Path(temp.name) / 'load.log'

    def classify(self, text, stage='load', kind='extension', encoding='utf-8-sig'):
        self.log.write_text(text, encoding=encoding)
        return diagnose(self.log, stage, kind)

    def test_native_parent_after_banner(self):
        msg = 'Ошибка добавления объекта CommonForm: нельзя добавлять объекты метаданных без загрузки родительского объекта.'
        result = self.classify('1С:Предприятие\n' * 40 + msg, encoding='utf-16')
        self.assertEqual((result['code'], result['diagnostics']), ('metadata-parent-required', [msg]))

    def test_xdto_requires_form_and_extension_and_load(self):
        msg = r'Исключение XDTO произошло при чтении файла- C:\src\CommonForms\Форма\Ext\Form.xml.'
        self.assertEqual(self.classify(msg)['code'], 'extension-form-xdto')
        for text, stage, kind in [(msg, 'update', 'extension'), (msg, 'load', 'own'),
                (msg.replace('Form.xml', 'Object.xml'), 'load', 'extension'),
                ('Ошибка открытия базы\n' + msg, 'load', 'extension')]:
            with self.subTest(stage=stage, kind=kind, text=text):
                self.assertEqual(self.classify(text, stage, kind)['code'], 'unclassified')

    def test_other_failures_and_bounded_output(self):
        self.assertEqual(self.classify('Неверное свойство объекта метаданных')['code'], 'metadata-load-rejected')
        self.assertEqual(self.classify('Переменная не определена (Склад)', 'modules')['code'], 'bsl-undefined-symbol')
        result = self.classify('Ошибка доступа\n' + ('A' * 9000 + '\n') * 10)
        self.assertEqual(result['code'], 'unclassified')
        self.assertEqual(len(result['diagnostics']), 6)
        self.assertLessEqual(max(map(len, result['diagnostics'])), 1200)
        self.assertFalse(self.classify('')['diagnostics'])


class FailedTestRetryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.id = '20261209_010101_0123456789'
        self.original = self.root/'work'/'runs'/self.id
        self.original.mkdir(parents=True)
        for name in ('source/mod.bsl', 'ib/1Cv8.1CD', 'bin/platform.exe', 'helper.py'):
            path = self.root/name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'original')
        self.cfg = {k: str(self.root/v) for k, v in (
            ('_project', '.'), ('dump', 'source'), ('test_ib', 'ib'), ('v8', 'bin/platform.exe'), ('work', 'work'))}
        self.cfg.update(retry_tests=True, retry_inputs=['helper.py'], test_cases=[
            {'id': name, 'kind': 'com', 'path': name+'.py'} for name in ('first','broken','last')])
        for case in tests.cases(self.cfg):
            case.path.write_text('raise RuntimeError("initial test")', encoding='utf-8')
        self.case = tests.cases(self.cfg)[1]
        self.fixture = self.original/'pre-test.1CD'
        pre_hash = tests.database_image(self.root/'ib', self.fixture)
        self.target = self.root/'ib/1Cv8.1CD'
        self.target.write_bytes(b'partially written by failed attempt')
        for name in ('static.json', 'comparison.json', 'case-broken.log', 'backup.log'):
            (self.original/name).write_text('recorded', encoding='utf-8')
        (self.original/'exported').mkdir()
        (self.original/'exported'/'mod.bsl').write_bytes(b'original')
        self.run = SimpleNamespace(folder=self.original, id=self.id, baseline=manifest(self.root/'source'))
        tests.record_failure(self.cfg, self.run, self.case, pre_hash, tests.retry_context(self.cfg, self.case), None)
        self.record = dict(status='failed', operation='release', stages=[
            dict(name='compare', status='succeeded'), dict(name='case-first', status='succeeded'),
            dict(name='case-broken', status='failed')])
        (self.original/'run.json').write_text(json.dumps(self.record), encoding='utf-8')

    def test_corrected_writing_test_runs_alone_on_pre_failure_state(self):
        self.case.path.write_text("import os\nfrom pathlib import Path\n"
            "p=Path(os.environ['ONECODEX_TEST_IB'])/'1Cv8.1CD'\nassert p.read_bytes()==b'original'\n"
            "p.write_bytes(b'posted')\n", encoding='utf-8')
        for _ in range(2):
            result = tests.retry(self.cfg, self.id)
            self.assertEqual((result['status'], result['scope']), ('ok', 'single-test'))
            self.assertEqual((result['performed'], result['remaining']), (['case-broken'], ['case-last']))
            self.assertEqual((Path(result['artifacts'])/'ib/1Cv8.1CD').read_bytes(), b'posted')
        self.assertEqual(self.target.read_bytes(), b'partially written by failed attempt')

    def test_still_failing_is_red(self):
        self.assertEqual(tests.retry(self.cfg, self.id)['status'], 'failed')

    def test_rejects_stale_inputs_and_modified_evidence(self):
        for path in (self.target, self.fixture, self.root/'source/mod.bsl', self.root/'helper.py',
                     self.root/'first.py', self.root/'bin/platform.exe', self.original/'comparison.json',
                     self.original/'case-broken.log', self.original/'exported/mod.bsl',
                     tests.ticket_store(self.cfg, self.id).path):
            with self.subTest(path=path):
                previous = path.read_bytes()
                path.write_bytes(b'changed')
                with self.assertRaises((ValueError, RuntimeError)):
                    tests.retry(self.cfg, self.id)
                path.write_bytes(previous)
        with self.assertRaises(ValueError):
            tests.retry(dict(self.cfg, test_usr='other'), self.id)

    def test_requires_platform_evidence(self):
        self.record['stages'][0]['status'] = 'failed'
        (self.original/'run.json').write_text(json.dumps(self.record), encoding='utf-8')
        with self.assertRaises(ValueError):
            tests.retry(self.cfg, self.id)

    def test_legacy_and_invalid_profiles(self):
        base = dict(self.cfg, test_cases=[], com_test='a', ui_scenario='b')
        self.assertEqual([c.name for c in tests.cases(base)], ['com', 'ui'])
        for rows in ({}, [dict(id=None, kind='ui', path='x')], self.cfg['test_cases']*2):
            with self.assertRaises(ValueError):
                tests.cases(dict(base, test_cases=rows))
        with self.assertRaises(ValueError):
            tests.retry_context(dict(self.cfg, retry_inputs=None), self.case)
        with self.assertRaises(ValueError):
            tests.retry(self.cfg, '../other')
