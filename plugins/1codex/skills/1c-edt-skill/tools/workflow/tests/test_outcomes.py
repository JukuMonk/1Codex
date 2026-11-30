"""Regression tests for the combined static gate, native markers and generator batches."""
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS))
import check_designer
import designer_lib as dl
import edt_validate
import lint_dump
import project_cli


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.dump = self.work/'source'
        shutil.copytree(TOOLS.parent/'tests/designer/fixtures/configuration', self.dump)
        self.module = next(self.dump.rglob('*.bsl'))
        self.cache = self.work/'cache'

    def preflight(self):
        return lint_dump.evaluate(self.dump, cache_dir=self.cache)

    def test_one_structural_scan_and_strict_root(self):
        with patch.object(check_designer, 'inspect_dump', wraps=check_designer.inspect_dump) as scan:
            self.assertEqual(self.preflight()['exit_code'], 0)
            self.assertEqual(scan.call_count, 1)
        (self.dump/'Configuration.xml').unlink()
        self.assertEqual(self.preflight()['exit_code'], 2)
        self.assertEqual(lint_dump.problems(self.dump), [])

    def test_incremental_findings_match_cold_and_apply_current_baseline(self):
        line = 'А = Справочники.Пример.ПустаяСсылка;\n'
        self.module.write_text(line,encoding='utf-8')
        first=self.preflight()
        self.assertEqual(first['exit_code'], 1)
        self.assertEqual(self.preflight()['errors'], first['errors'])
        self.assertEqual(self.preflight()['cache']['reused'], 1)
        self.assertEqual(lint_dump.evaluate(self.dump,remember=True)['exit_code'],0)
        self.assertEqual(self.preflight()['exit_code'], 0)
        self.module.write_text(line*2,encoding='utf-8')
        report=self.preflight()
        self.assertEqual(report['errors'], lint_dump.evaluate(self.dump)['errors'])
        self.assertEqual((report['known'], len(report['errors']), report['cache']['analyzed']), (1,1,1))
        next(self.cache.glob('*.json')).write_text('damaged',encoding='ascii')
        self.assertEqual(self.preflight()['errors'], report['errors'])
        self.module.unlink()
        self.assertEqual(self.preflight()['cache']['reused'], 0)

    def test_changed_form_is_checked_even_on_module_cache_hit(self):
        path = self.dump/'Catalogs/тстТовары/Forms/Имя/Ext'
        (path/'Form').mkdir(parents=True)
        (path/'Form/Module.bsl').write_text('&НаКлиенте\nПроцедура Тест()\nА = Параметры.Товар;\nКонецПроцедуры\n', encoding='utf-8')
        (path/'Form.xml').write_text('<Form/>', encoding='utf-8')
        self.assertEqual(self.preflight()['exit_code'],0)
        (path/'Form.xml').write_text('<Form><Parameter name="Товар"><Type/></Parameter></Form>', encoding='utf-8')
        changed = self.preflight()
        self.assertEqual(changed['exit_code'], 1)
        self.assertGreater(changed['cache']['reused'],0)
        self.assertIn('Параметры.Товар',str(changed['errors']))
        self.assertEqual(lint_dump.evaluate(self.dump,cache_dir=self.dump/'cache')['exit_code'],2)

    def test_batch_preserves_unicode_offsets_and_unrelated_xml(self):
        document = '<Form><!--🚚--><InputField name="Товар"><DataPath>A</DataPath></InputField><Group><InputField name="Цена"><Visible>true</Visible></InputField></Group></Form>'
        expected = document.replace('</DataPath>', '</DataPath>\n\t<Visible>false</Visible>').replace('>true<','>false<')
        hidden = dl.form_hide_many(document,['Цена','Товар'])
        self.assertEqual(hidden, expected)
        self.assertEqual(dl.form_hide_many(hidden,['Товар','Цена']), hidden)
        with self.assertRaises(ValueError):
            dl.form_hide_many(document,['Цена','Нет'])

    def test_native_tsv_errors_are_decided_from_markers(self):
        tsv = self.work/'markers.tsv'
        tsv.write_text('2026\tConfiguration error\t\tAudit\t\tМодуль\tline 2\tUnknown variable\n'
                       '2026\tMinor\t\tAudit\trule\tМодуль\tline 1\tStyle\n',encoding='utf-8-sig')
        counts, errors = edt_validate.markers(tsv, {'Configuration error'})
        self.assertEqual(sum(counts.values()),2)
        self.assertEqual([e['location'] for e in errors],['line 2'])
        tsv.write_text('invalid',encoding='utf-8')
        with self.assertRaises(ValueError):
            edt_validate.markers(tsv, set())

    def test_explicit_acceptance_levels_required_for_test(self):
        with patch.object(project_cli,'validate_settings'):
            with self.assertRaisesRegex(ValueError,'UI scenario'):
                project_cli.execute({'_project':self.work,'dump':self.dump,'configuration_kind':'own',
                                     'required_test_levels':['ui']}, 'test')
