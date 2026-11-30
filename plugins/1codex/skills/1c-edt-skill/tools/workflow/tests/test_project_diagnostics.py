from pathlib import Path
import shutil
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS))
import lint_dump
import project_cli


class CommonModuleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.source = self.work/'source'
        shutil.copytree(TOOLS.parent/'tests/designer/fixtures/configuration', self.source)
        self.provider = self.source/'CommonModules/тстСервис/Ext/Module.bsl'
        self.caller = self.source/'Ext/SessionModule.bsl'
        self.caller.parent.mkdir(exist_ok=True)

    def check(self, **options):
        return lint_dump.evaluate(self.source, cache_dir=self.work/'cache', **options)

    def test_callee_change_rechecks_unchanged_caller_and_baseline(self):
        self.caller.write_text('Procedure Test()\n x = ТСТСЕРВИС.Проверка();\nEndProcedure', encoding='utf8')
        original = self.provider.read_bytes()
        self.assertEqual(self.check()['exit_code'], 0)
        self.provider.write_text('Function Проверка()\nEndFunction', encoding='utf8')
        result = self.check()
        self.assertGreater(result['cache']['reused'], 0)
        self.assertEqual(result['exit_code'], 1)
        self.assertIn('строка 2:', result['errors'][0])
        self.assertEqual(self.check(remember=True)['known'], 1)
        self.assertEqual(self.check()['exit_code'], 0)
        self.provider.write_bytes(original)
        self.assertEqual(self.check()['known'], 0)

    def test_ambiguous_and_non_code_references(self):
        for text in [
            'Procedure A(тстСервис)\n тстСервис.Unknown();\nEndProcedure',
            'Procedure A()\n тстСервис = 1;\n тстСервис.Unknown();\nEndProcedure',
            'Procedure A()\n x.\n тстСервис.Unknown();\nEndProcedure',
            'Procedure A()\n // тстСервис.Unknown();\n х = "тстСервис.Unknown()\n|""цитата""";\nEndProcedure',
            '#If Server Then\nProcedure A()\n тстСервис.Unknown();\nEndProcedure\n#EndIf',
        ]:
            with self.subTest(text=text):
                self.caller.write_text(text, encoding='utf8')
                self.assertEqual(self.check()['errors'], [])

    def test_conditional_exports_and_partial_configurations(self):
        self.caller.write_text('Procedure A()\n тстСервис.Unknown();\nEndProcedure',encoding='utf8')
        self.provider.write_text('#Если Сервер Тогда\nФункция Проверка() Экспорт\nКонецФункции\n#КонецЕсли', encoding='utf8')
        self.assertEqual(self.check()['errors'], [])
        self.provider.write_text('Function Проверка() Export\nEndFunction', encoding='utf8')
        self.assertTrue(self.check()['errors'])
        self.assertEqual(self.check(configuration_kind='extension')['errors'], [])
        self.assertEqual(self.check(require_root=False)['errors'], [])

    def test_form_attribute_can_supply_receiver(self):
        form = self.source/'Catalogs/тстТовары/Forms/Форма/Ext'
        (form/'Form').mkdir(parents=True)
        (form/'Form.xml').write_text('<Form><Attributes><Attribute name="тстСервис"/></Attributes></Form>', encoding='utf8')
        (form/'Form/Module.bsl').write_text('Procedure A()\n тстСервис.Unknown();\nEndProcedure', encoding='utf8')
        self.assertEqual(self.check()['errors'], [])


class ProjectModeTests(unittest.TestCase):
    def test_native_command_per_context(self):
        self.assertEqual(project_cli.platform_checks({}), [
            ('modules',['/CheckModules','-ThinClient','-Server','-ExternalConnection'])])
        thick = '-ThickClientServerManagedApplication'
        self.assertEqual(project_cli.platform_checks({'check_modes':['-Server', thick, thick]}), [
            ('modules',['/CheckModules','-Server']), ('config-contexts',['/CheckConfig',thick])])
        self.assertEqual(project_cli.platform_checks({'check_modes':[thick]}), [
            ('config-contexts',['/CheckConfig',thick])])
        for invalid in ([], '-Server', ['-Server /DumpIB']):
            with self.assertRaises(ValueError):
                project_cli.platform_checks({'check_modes':invalid})
