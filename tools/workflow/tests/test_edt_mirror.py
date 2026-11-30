"""Reuse a converted project only for byte-verified, existing BSL modules."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TOOLS))
from edt_mirror import Mirror
import edt_validate
from workflow.source_guard import manifest


class MirrorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.work = root/'runs'
        self.source = root/'source'
        self.cli = root/'installation/edt'
        self.cli.parent.mkdir()
        self.cli.write_bytes(b'cli')
        for name in ['configuration/config.ini','configuration/org.eclipse.equinox.simpleconfigurator/bundles.info']:
            file = self.cli.parent/name
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(b'version1')
        self.mod = self.source/'CommonModules/Test/Ext/Module.bsl'
        self.mod.parent.mkdir(parents=True)
        self.mod.write_bytes(b'\xef\xbb\xbf' + b'original\r\n')
        (self.source/'Configuration.xml').write_text('<meta/>')
        self.mirror = Mirror(self.work, self.source/'..'/'source', self.cli)
        self.workspace = self.mirror.create()
        (self.workspace/'.metadata').mkdir()
        self.project = self.workspace/'Audit'
        self.target = self.project/'src/CommonModules/Test/Module.bsl'
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'original\r\n')
        (self.project/'.project').write_text('<projectDescription/>')
        self.inputs = manifest(self.source)
        self.mirror.remember(self.workspace, self.inputs, self.source)

    def test_changes_one_existing_module_and_invalidates_unfinished_refresh(self):
        self.mod.write_bytes(b'\xef\xbb\xbfchanged\r\n')
        prepared = self.mirror.prepare(manifest(self.source))
        self.assertEqual((prepared[0],prepared[2]), (self.workspace,1))
        self.assertEqual(self.target.read_bytes(),b'changed\r\n')
        self.assertFalse(self.mirror.state_file.exists())
        self.assertIsNone(self.mirror.prepare(manifest(self.source)))

    def test_rejects_changed_metadata_added_removed_modules_and_external_edits(self):
        for digest in [dict(self.inputs, **{'Configuration.xml':'new'}),
                       dict(self.inputs, **{'Extra.bsl':'new'}), {'Configuration.xml':self.inputs['Configuration.xml']}]:
            self.assertIsNone(self.mirror.prepare(digest))
        self.target.write_bytes(b'outside edit')
        self.assertIsNone(self.mirror.prepare(self.inputs))
        self.assertEqual(self.target.read_bytes(), b'outside edit')

    def test_rejects_unproven_conversion_empty_module_and_new_installation(self):
        self.target.write_bytes(b'converted differently')
        self.mirror.remember(self.workspace, self.inputs, self.source)
        self.mod.write_bytes(b'changed')
        self.assertIsNone(self.mirror.prepare(manifest(self.source)))
        self.target.write_bytes(b'changed')
        self.mirror.remember(self.workspace, manifest(self.source), self.source)
        self.mod.write_bytes(b'')
        self.assertIsNone(self.mirror.prepare(manifest(self.source)))
        self.cli.write_bytes(b'new version')
        self.assertIsNone(Mirror(self.work,self.source,self.cli).prepare(self.inputs))

    def test_corrupt_cache_preserves_source_and_falls_back(self):
        self.mirror.state_file.write_text('{damaged',encoding='utf-8')
        self.assertIsNone(self.mirror.prepare(self.inputs))
        self.assertEqual(self.inputs,manifest(self.source))

    def test_runtime_failure_cannot_reuse_previous_tsv(self):
        (self.workspace/'markers.tsv').write_text('',encoding='utf-8')
        with patch.object(edt_validate.subprocess,'run') as run:
            run.return_value.returncode = 0
            result = edt_validate.validate(self.cli,self.source,self.work,reuse_project=True)
        self.assertEqual(result['exit_code'],2)
        self.assertEqual(result['route'], 'reuse-project')
        self.assertFalse(self.mirror.state_file.exists())
        self.assertFalse((Path(result['artifacts'])/'markers.tsv').exists())
