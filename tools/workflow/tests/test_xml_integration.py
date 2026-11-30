import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS))
import config_delta
import designer_lib
import xml_diagnostics


class XmlIntegrationTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.source = self.work / 'русский проект'
        self.base = self.work / 'целевая база'
        self.source.mkdir()
        self.base.mkdir()

    def write(self, root, relative, text):
        f = root / relative
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding='utf8')

    def test_owner_of_removed_module_comes_from_target(self):
        owner = 'Documents/Оплата.xml'
        module = 'Documents/Оплата/Ext/ObjectModule.bsl'
        self.write(self.source, owner, '<unapproved/>')
        self.write(self.base, owner, '<accepted/>')
        self.write(self.base, module, 'Сообщить("старый");')
        plan = config_delta.plan(self.source, self.base, [module])
        self.assertEqual(plan, dict(changed=[], deleted=[module], load_files=[owner]))
        out = self.work / 'scoped'
        config_delta.overlay(self.base, self.source, out, plan)
        self.assertEqual((out/owner).read_text(), '<accepted/>')
        self.assertFalse((out/module).exists())

    def test_git_base_in_nested_dump_and_different_IB(self):
        def git(*args):
            subprocess.run(['git','-C',str(self.work),*args],check=True,capture_output=True)
        git('init','-q')
        name = 'Documents/Оплата/Ext/ObjectModule.bsl'
        self.write(self.source, name, 'original')
        git('add','.')
        git('-c','user.email=test@localhost','-c','user.name=Test','commit','-qm','source')
        self.write(self.source, name, 'revision')
        selected = config_delta.git_paths(self.source, 'HEAD')
        self.assertEqual(selected, [name])
        for target in ('original','revision'):
            self.write(self.base, name, target)
            config_delta.verify_git_base(self.source,'HEAD',self.base,selected)
        self.write(self.base, name, 'a different IB')
        with self.assertRaisesRegex(ValueError,'differs'):
            config_delta.verify_git_base(self.source,'HEAD',self.base,selected)

    def test_root_created_by_adapter_and_invalid_property(self):
        tool = [sys.executable, str(TOOLS/'xml_tool.py')]
        r = subprocess.run(tool+['cf-init','-Name','Торговля','-Synonym','Склад & торговля',
                                 '-FormatVersion','2.20','-CompatibilityMode','Version8_3_27',
                                 '-OutputDir',str(self.source)],capture_output=True,encoding='utf8')
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        self.assertEqual(json.loads(r.stdout)['exit_code'],0)
        self.assertFalse(xml_diagnostics.root_findings(self.source))
        root = self.source/'Configuration.xml'
        root.write_text(root.read_text(encoding='utf-8-sig').replace('<ScriptVariant>Russian',
                                                                      '<ScriptVariant>Broken'),encoding='utf8')
        self.assertIn('ScriptVariant',xml_diagnostics.root_findings(self.source)[0])
        self.assertTrue(designer_lib.load_rejections('Неверное значение перечисления'))
        self.assertFalse(designer_lib.load_rejections('Обновление конфигурации успешно завершено'))
