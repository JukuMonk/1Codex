"""Build a new object as a reviewable overlay using an accepted object as its model."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


def build(argv, vendor, commands):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from', dest='model', required=True, type=Path)
    parser.add_argument('--name', required=True)
    parser.add_argument('--synonym')
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    model, output = args.model.resolve(), args.out.resolve()
    if not args.name.isidentifier():
        raise ValueError('Invalid 1C identifier: ' + args.name)
    if output.exists():
        raise ValueError('Draft output already exists: ' + str(output))
    root = next((d for d in model.parents if (d/'Configuration.xml').is_file()), None)
    if root is None or not model.is_file() or model.parent.parent != root:
        raise ValueError('Expected a top-level object XML in a Designer configuration')
    if output.is_relative_to(root) or (model.parent/(args.name+'.xml')).exists():
        raise ValueError('Use a new object name and an output directory outside the accepted source')
    root_xml = ET.parse(root/'Configuration.xml')
    donor = ET.parse(model)
    kind = donor.getroot()[0].tag.rsplit('}',1)[-1]
    children = root_xml.find('{*}Configuration/{*}ChildObjects')
    if children is None or any((n.text or '').casefold()==args.name.casefold() for n in children.findall('{*}'+kind)):
        raise ValueError('Configuration has no ChildObjects or already contains the destination name')
    log = []
    def tool(name,*params):
        r = subprocess.run([sys.executable,'-X','utf8',str(vendor/commands[name]),*map(str,params)],
                           capture_output=True,encoding='utf-8',errors='replace')
        message = (r.stdout+'\n'+r.stderr).strip()
        if r.returncode:
            raise ValueError(message)
        log.extend(message.splitlines())
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='1codex-object-',dir=output.parent) as work:
        result = Path(work)/'draft'
        tree = result/'overlay'
        tree.mkdir(parents=True)
        shutil.copyfile(root/'Configuration.xml',tree/'Configuration.xml')
        spec = result/'object.json'
        tool('meta-decompile','-ObjectPath',model,'-OutputPath',spec)
        data = json.loads(spec.read_text('utf-8-sig'))
        data.update(name=args.name,synonym=args.synonym or args.name)
        for property_name in ('objectPresentation','listPresentation','extendedObjectPresentation','extendedListPresentation'):
            data.pop(property_name,None)
        spec.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        tool('meta-compile','-JsonPath',spec,'-OutputDir',tree)
        obj = tree/model.parent.name/(args.name+'.xml')
        tool('meta-validate','-ObjectPath',obj,'-ConfigDir',root)
        owner = ET.parse(tree/'Configuration.xml').find('{*}Configuration/{*}ChildObjects')
        if owner is None or args.name not in [e.text for e in owner.findall('{*}'+kind)]:
            raise ValueError('New object is missing from the generated Configuration.xml')
        ids = {n.get('uuid') for n in donor.iter() if n.get('uuid')}
        generated_ids = {n.get('uuid') for n in ET.parse(obj).iter() if n.get('uuid')}
        if not generated_ids or ids & generated_ids:
            raise ValueError('Generated metadata reused an identifier from the model')
        (result/'generation.log').write_text('\n'.join(log)+'\n',encoding='utf-8')
        result.rename(output)
    return {'tool':'draft','exit_code':0,'object':data['type']+'.'+args.name,'directory':str(output),
            'definition':'object.json','overlay':'overlay','log':'generation.log',
            'warnings':[line for line in log if '[WARN]' in line or line.lstrip().startswith(('WARNING','! '))]}
