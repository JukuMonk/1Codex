import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.workflow import task_context as context, task_plan


class TaskContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.module = self.root / 'Общий модуль.bsl'
        self.module.write_text('Функция Проверка() Экспорт', encoding='utf-8-sig')
        self.note = dict(goal='Сверить вызов', decisions=['Сохранить UUID'],
                         next='Проверить форму', watch=[self.module.name])

    def test_digest_tracks_contents_and_only_selected_files(self):
        context.save(self.root, 'R-1', self.note)
        (self.root / 'unrelated.xml').write_bytes(b'new')
        restored = context.restore(self.root, 'R-1')
        self.assertEqual(restored['status'], 'unchanged')
        self.assertEqual(restored['note'], self.note)
        self.assertNotIn('sha256', restored)
        self.assertNotIn('Функция', json.dumps(restored, ensure_ascii=False))
        self.module.write_text('Функция Проверка(Код) Экспорт', encoding='utf-8-sig')
        restored = context.restore(self.root, 'R-1')
        self.assertEqual(restored['status'], 'needs_review')
        self.assertEqual(restored['changed'], [self.module.name])
        self.module.unlink()
        restored = context.restore(self.root, 'R-1')
        self.assertEqual(restored['missing'], [self.module.name])
        self.assertEqual(restored['status'], 'needs_review')

    def test_plan_revision_and_evidence_are_owned_by_the_plan(self):
        plan = self.root / '.platform/task.json'
        task_plan.create(plan, 'Заявка', [dict(id='7.A', requirement='Выбор строк',
                                              acceptance=['Остальные строки сохранены'])],
                         'r1', self.root)
        before = plan.read_bytes()
        context.save(self.root, 'R-2', dict(self.note, watch=['.platform/task.json'],
                                          checks=['Проверено в прошлой редакции']))
        self.assertEqual(plan.read_bytes(), before)
        task_plan.set_revision(plan, 'r2')
        self.assertEqual(context.restore(self.root, 'R-2')['changed'], ['.platform/task.json'])
        self.assertEqual(task_plan.report(plan)['points'][0]['status'], 'unverified')

    def test_isolation_and_conflicting_updates(self):
        context.save(self.root, 'A', self.note)
        context.save(self.root, 'B', dict(self.note, goal='Вторая задача', watch=[]))
        self.assertEqual(context.restore(self.root, 'B')['status'], 'untracked')
        generation = context.restore(self.root, 'A')['generation']
        updated = dict(self.note, next='Запустить UI')
        context.save(self.root, 'A', updated, expect=generation)
        for stale in (0, generation):
            with self.assertRaisesRegex(ValueError, 'conflict'):
                context.save(self.root, 'A', self.note, expect=stale)
        self.assertEqual(context.restore(self.root, 'A')['note'], updated)
        self.assertEqual(context.restore(self.root, 'B')['note']['goal'], 'Вторая задача')
        with self.assertRaises(FileNotFoundError):
            context.restore(self.root, 'unknown')

    def test_bad_inputs_or_interrupted_write_keep_previous_note(self):
        context.save(self.root, 'A', self.note)
        for change in (dict(goal=' '), dict(next='x' * 6001), dict(unknown_field='bad'),
                       dict(watch=['../outside']), dict(watch=['C:/outside']),
                       dict(watch=['.platform/context/task-A.json']),
                       dict(watch=['a'] * 2), dict(watch='file')):
            with self.subTest(change=list(change)), self.assertRaises(ValueError):
                context.save(self.root, 'A', dict(self.note, **change), expect=1)
        with self.assertRaises(ValueError):
            context.save(self.root, '../B', self.note)
        with self.assertRaises(FileNotFoundError):
            context.save(self.root, 'A', dict(self.note, watch=['absent.bsl']), expect=1)
        with patch.object(context.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                context.save(self.root, 'A', dict(self.note, next='bad'), expect=1)
        self.assertEqual(context.restore(self.root, 'A')['note'], self.note)
        self.assertEqual(len(list((self.root / '.platform/context').iterdir())), 1)

    def test_restore_revalidates_task_identity_and_watched_paths(self):
        context.save(self.root, 'A', self.note)
        path = self.root / '.platform/context/task-A.json'
        original = json.loads(path.read_text(encoding='utf-8'))
        for change in (dict(task='B'), dict(status='verified'), dict(sha256={}),
                       dict(note=dict(self.note, watch=['../other']), sha256={'../other': '0' * 64})):
            path.write_text(json.dumps(dict(original, **change)), encoding='utf-8')
            with self.assertRaises(ValueError):
                context.restore(self.root, 'A')

    def test_cli_round_trip_and_invalid_input(self):
        def run(action, payload=b''):
            return subprocess.run([sys.executable, context.__file__, action, 'P.1',
                                   '--project', str(self.root)], input=payload, capture_output=True)
        payload = json.dumps(self.note, ensure_ascii=False).encode('utf-8-sig')
        self.assertEqual(json.loads(run('save', payload).stdout)['generation'], 1)
        self.assertNotEqual(run('save', b'not-json').returncode, 0)
        self.assertEqual(json.loads(run('restore').stdout)['note'], self.note)
