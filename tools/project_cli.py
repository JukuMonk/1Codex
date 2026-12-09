"""Explicit Designer project workflow. All database operations target test_ib only."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET

import check_designer
import config_delta
import designer_diagnostics
import project_tests
import designer_lib as dl
import lint_dump
from workflow.resource_lock import base_lease
from workflow.source_guard import FrozenRun, project_lock, cosmetic_equivalent
from workflow import timing


def read_config(path):
    path=Path(path).resolve()
    cfg=json.loads(path.read_text(encoding='utf-8-sig'))
    cfg['_project']=str(path.parent)
    for key in ('dump','work','v8','test_ib','production_ib','release_target','ui_scenario','manager_source','lint_baseline','edt_cli'):
        if cfg.get(key): cfg[key]=str((path.parent/Path(cfg[key])).resolve())
    cfg.setdefault('work',str(path.parent/'.platform'))
    return cfg


def platform_checks(cfg):
    """Route compiler contexts to the Designer command that actually checks them."""
    modes = cfg.get('check_modes', ['-ThinClient', '-Server', '-ExternalConnection'])
    if not isinstance(modes, list) or not modes or not all(
            isinstance(mode, str) and re.fullmatch(r'-[A-Za-z][A-Za-z0-9]*', mode) for mode in modes):
        raise ValueError('check_modes must be a nonempty list of Designer context flags')
    config_only = {'-thickclientmanagedapplication', '-thickclientservermanagedapplication',
                   '-thickclientserverordinaryapplication', '-externalconnectionserver'}
    modules, config = [], []
    for mode in dict.fromkeys(modes):
        (config if mode.lower() in config_only else modules).append(mode)
    checks = []
    if modules:
        checks.append(('modules', ['/CheckModules', *modules]))
    if config:
        checks.append(('config-contexts', ['/CheckConfig', *config]))
    return checks


def project_edt_cli(cfg):
    if cfg.get('edt_cli'):
        return Path(cfg['edt_cli'])
    command = shutil.which('1cedtcli')
    if command:
        return Path(command)
    if os.name == 'nt' and os.environ.get('LOCALAPPDATA'):
        installations = Path(os.environ['LOCALAPPDATA']) / '1C/1cedtstart/installations'
        candidates = list(installations.glob('*/1cedt/1cedtcli.exe'))
        if len(candidates) == 1:
            return candidates[0]
    raise ValueError('Set edt_cli in the project profile to the intended 1cedtcli executable')


def watch_project(cfg, stop_file, verbose):
    import edt_watch
    if not cfg.get('dump') or cfg.get('configuration_kind') in ('extension', 'external'):
        raise ValueError('edt-watch requires the XML dump of a standalone configuration')
    for report in edt_watch.watch(Path(cfg['dump']), project_edt_cli(cfg), Path(cfg['work']) / 'edt-watch',
                                  0.5, cfg.get('timeout', 300), stop_file, {'Configuration error'}):
        if not verbose:
            report = {**report, 'errors': report['errors'][:3]}
        print(json.dumps(report, ensure_ascii=False), flush=True)


def doctor(cfg):
    missing=[]
    for key in ('dump','configuration_kind','metadata_version'):
        if not cfg.get(key): missing.append(key)
    source=Path(cfg.get('dump') or '__absent__')
    v8=Path(cfg.get('v8') or '__absent__')
    test=Path(cfg.get('test_ib') or '__absent__')
    ready=not missing and source.is_dir() and v8.is_file() and (test/'1Cv8.1CD').is_file() and os.name=='nt'
    result={'python':sys.version.split()[0],'python_bits':struct.calcsize('P')*8,'os':os.name,
        'missing_settings':missing,'source_exists':source.is_dir(),'platform_executable_exists':v8.is_file(),
        'test_base_exists':(test/'1Cv8.1CD').is_file(),'ready_for_platform':ready,
        'dependencies':{name:importlib.util.find_spec(name) is not None for name in ('win32com','PIL')},
        'com_registered':False,'interactive_screen':False,'platform_version':None}
    if os.name=='nt':
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,(cfg.get('com') or 'V83.COMConnector')+'\\CLSID') as k:
                clsid=winreg.QueryValueEx(k,None)[0]
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT,'CLSID\\'+clsid+'\\InprocServer32') as k:
                com_path=Path(winreg.QueryValueEx(k,None)[0])
                result['com_registered']=com_path.is_file()
                result['com_matches_selected_platform']=com_path.parent==v8.parent
                result['com_platform_version']=com_path.parent.parent.name
        except OSError:pass
        import ctypes
        result['interactive_screen']=ctypes.windll.user32.GetSystemMetrics(0)>0
        if v8.is_file():
            script="(Get-Item -LiteralPath '"+str(v8).replace("'","''")+"').VersionInfo.ProductVersion"
            r=subprocess.run(['powershell','-NoProfile','-Command',script],capture_output=True,text=True,timeout=15)
            if r.returncode==0:result['platform_version']=r.stdout.strip()
    return result


def validate_settings(cfg):
    for key in ('dump','v8','test_ib','configuration_kind','metadata_version'):
        if not cfg.get(key):raise ValueError('Missing setting: '+key)
    kind=cfg['configuration_kind']
    if kind not in ('own','vendor','extension','external'):raise ValueError('Unsupported configuration kind')
    if kind != 'external':
        platform_checks(cfg)
    if kind=='vendor' and (not cfg.get('load_files') or cfg.get('load_files')=='auto'):
        raise ValueError('Vendor configuration requires an explicit delta file list')
    if kind=='extension' and not cfg.get('extension'):raise ValueError('Extension name is required')
    if 'load_files' in cfg and cfg['load_files']!='auto' and not (isinstance(cfg['load_files'],list) and
                                    all(isinstance(path,str) for path in cfg['load_files'])):
        raise ValueError('load_files must be a list of paths relative to dump')
    source=Path(cfg['dump']).resolve();work=Path(cfg['work']).resolve();test=Path(cfg['test_ib']).resolve()
    if cfg.get('git_base') and cfg.get('load_files') != 'auto':
        raise ValueError('git_base selects candidate paths for load_files=auto')
    for path in document_files_list(cfg):
        config_delta.relative(source, path)
    if work.is_relative_to(source) or test.is_relative_to(source):raise ValueError('Work and test base must be outside source')
    if Path(cfg.get('_project',work.parent)).resolve().is_relative_to(source):raise ValueError('Project JSON must be outside source')
    if cfg.get('production_ib') and test==Path(cfg['production_ib']).resolve():raise ValueError('Test base is the production base')
    if not (test/'1Cv8.1CD').is_file():raise ValueError('A separate existing test base is required')
    if not Path(cfg['v8']).is_file():raise ValueError('Platform executable not found')
    with dl.generation_context(cfg['metadata_version']): pass
    roots=list(source.glob('*.xml'))
    for path in roots:
        tree=ET.parse(path).getroot()
        if check_designer.local(tree.tag)=='MetaDataObject':
            if tree.get('version')!=cfg['metadata_version']:raise ValueError('Configured XML format differs from source')
            compatibility=tree.findtext('{*}Configuration/{*}Properties/{*}CompatibilityMode')
            if cfg.get('compatibility_mode') and compatibility and compatibility!=cfg['compatibility_mode']:
                raise ValueError('Configured compatibility differs from source')


def compare(source,exported):
    def files(path):
        # Bootstrap instructions are protected as inputs but are not 1C deployment files.
        ancillary={'ConfigDumpInfo.xml','AGENTS.md','.gitignore','.accepted'}
        return {p.relative_to(path).as_posix():p for p in path.rglob('*')
                if p.is_file() and p.relative_to(path).as_posix() not in ancillary}
    a,b=files(Path(source)),files(Path(exported))
    errors=['File set differs: '+name for name in sorted(a.keys()^b.keys())]
    cosmetic=[]
    for name in sorted(a.keys()&b.keys()):
        if a[name].read_bytes()==b[name].read_bytes():continue
        if cosmetic_equivalent(a[name],b[name]):cosmetic.append(name)
        else:errors.append('Content differs: '+name)
    return {'errors':errors,'cosmetic':cosmetic,'compared_files':len(a.keys()&b.keys())}


class StageError(RuntimeError):
    def __init__(self, name, artifacts):
        super().__init__('Stage failed: '+name)
        self.stage = name
        self.artifacts = artifacts


def external_suffix(folder):
    roots = [node for path in Path(folder).glob('*.xml') for node in ET.parse(path).getroot()
             if check_designer.local(node.tag) in ('ExternalDataProcessor', 'ExternalReport')]
    if len(roots) != 1:
        raise ValueError('Expected one ExternalDataProcessor or ExternalReport in the source root')
    return '.erf' if check_designer.local(roots[0].tag) == 'ExternalReport' else '.epf'


def execute(cfg,action, *, journal=None, parent=None):
    validate_settings(cfg)
    project=Path(cfg['_project']);source=Path(cfg['dump']);kind=cfg['configuration_kind']
    if action=='release':
        if not cfg.get('release_target'):raise ValueError('release_target is required')
        target=Path(cfg['release_target'])
        if target.is_relative_to(source) or target.is_relative_to(Path(cfg['test_ib'])):raise ValueError('Unsafe release target')
        if target.suffix.lower()!=(external_suffix(source) if kind=='external' else '.cf'):raise ValueError('Unexpected release extension')
    if action in ('test', 'release'):
        levels = cfg.get('required_test_levels', ['com','ui'] if action == 'release' else [])
        if not isinstance(levels, list) or any(s not in ('com', 'ui') for s in levels):
            raise ValueError('required_test_levels must be a list of com/ui levels')
        tests = project_tests.cases(cfg)
        for level in levels:
            if not any(case.kind == level for case in tests):
                required = 'UI scenario' if level == 'ui' else 'COM acceptance hook'
                raise ValueError(f'{action} requires {required}')
    run=None;status='failed'
    with project_lock(project,cfg['work']), base_lease(project, cfg['test_ib']):
        owns_journal = journal is None
        if owns_journal:
            journal=timing.create(project,action,scenario='project-'+action,environment=cfg.get('platform_version'),
                                 dataset=cfg.get('dataset'),revision=cfg.get('skill_revision'))
        try:
            run=FrozenRun(project,source,action,platform=cfg['work'])
            def stage(name,callback):
                with timing.stage(journal,name,parent) as sid:
                    code=run.stage(name,callback)
                    if code:
                        timing.signal(journal, sid, 'warning', 'Проверка вернула код '+str(code))
                        raise StageError(name, run.folder)
            baseline=cfg.get('lint_baseline') or str(source.parent/'lint_baseline.txt')
            expected = run.snapshot
            delta = None
            def static_checks():
                docs = delta['load_files'] if delta is not None and not cfg.get('validate_documents') else document_files(cfg)
                report = lint_dump.evaluate(expected, baseline, configuration_kind=kind, document_files=docs)
                (run.folder/'static.json').write_text(json.dumps(report, ensure_ascii=False), encoding='utf-8')
                return report['exit_code']
            kw={'user':cfg.get('test_usr',''),'timeout':cfg.get('timeout',300)}
            v8,ib=cfg['v8'],cfg['test_ib']
            def platform(name,args):
                with base_lease(project,ib):
                    code,text,seconds=dl.designer(v8,ib,args,str(run.folder/(name+'.log')),**kw)
                if name in ('load','load-update','build') and dl.load_rejections(text):
                    return code or 1
                if code or re.search(r'\b(?:Ошибка|Error|Exception|Исключение)(?=\s|:|\()',text,re.I):return code or 1
                return 0
            extension=['-Extension "'+cfg['extension']+'"'] if kind=='extension' else []
            if kind != 'external' and ('load_files' in cfg or action == 'plan'):
                base = run.folder/'target-before'
                base.mkdir()
                stage('target-before', lambda:platform('target-before',[f'/DumpConfigToFiles "{base}"','-Format Hierarchical']+extension))
                selection = cfg.get('load_files','auto')
                if cfg.get('git_base'):
                    git_names = set(config_delta.git_paths(source, cfg['git_base']))
                    selection = sorted(git_names & (config_delta.names(base) | config_delta.names(run.snapshot)))
                    config_delta.verify_git_base(source, cfg['git_base'], base, selection)
                delta = config_delta.plan(run.snapshot, base, selection)
                (run.folder/'delta.json').write_text(json.dumps(delta, ensure_ascii=False,indent=2), encoding='utf-8')
                if action == 'plan':
                    status='ok'
                    return {'status':status, 'target':ib, **delta, 'artifacts':str(run.folder)}
                expected = run.folder/'scoped'
                config_delta.overlay(base, run.snapshot, expected, delta)
                run.seal(expected)
            elif action=='plan':
                raise ValueError('External reports and processors are built as a single artifact')
            stage('static', static_checks)
            stage('backup',lambda:platform('backup',['/DumpIB "'+str(run.folder/'before.dt')+'"']))
            if kind=='external':
                roots=[p for p in run.snapshot.glob('*.xml') if check_designer.local(ET.parse(p).getroot().tag)=='MetaDataObject']
                artifact=run.folder/('external'+external_suffix(run.snapshot))
                stage('build',lambda:platform('build',['/LoadExternalDataProcessorOrReportFromFiles "'+str(roots[0])+'" "'+str(artifact)+'"']))
            else:
                args=['/LoadConfigFromFiles "'+str(expected)+'"']+extension
                if delta is not None:
                    listing=run.folder/'delta.txt'
                    config_delta.write_list(expected, delta['load_files'], listing)
                    args+=['-listFile "'+str(listing)+'"']
                has_changes = delta is None or bool(delta['load_files'])
                if kind == 'own' and has_changes:
                    stage('load-update',lambda:platform('load-update',args+['/UpdateDBCfg']))
                elif has_changes:
                    stage('load',lambda:platform('load',args))
                if kind != 'own' or not has_changes:
                    stage('update',lambda:platform('update',['/UpdateDBCfg']+extension))
                for name, flags in platform_checks(cfg):
                    stage(name, lambda name=name, flags=flags: platform(name, flags+extension))
            exported=run.folder/'exported';exported.mkdir()
            dump_args=['/DumpExternalDataProcessorOrReportToFiles "'+str(exported)+'" "'+str(artifact)+'"'] if kind=='external' else ['/DumpConfigToFiles "'+str(exported)+'"','-Format Hierarchical']+extension
            stage('dump',lambda:platform('dump',dump_args))
            comparison=compare(expected,exported)
            (run.folder/'comparison.json').write_text(json.dumps(comparison,ensure_ascii=False,indent=2),encoding='utf-8')
            stage('compare',lambda:bool(comparison['errors']))
            if action in ('test','release'):
                test_artifact = artifact if kind == 'external' else None
                for case in tests:
                    fixture = run.folder / 'pre-test.1CD'
                    fixture_hash = None
                    keep_fixture = False
                    if cfg.get('retry_tests') is True:
                        try:
                            context = project_tests.retry_context(cfg, case)
                            fixture_hash = project_tests.database_image(Path(ib), fixture)
                        except (OSError, ValueError, RuntimeError) as exc:
                            run.record['retry_unavailable'] = str(exc)
                    try:
                        stage(case.name, lambda: project_tests.run_case(cfg, case, ib, run.folder, test_artifact))
                    except StageError as exc:
                        if fixture_hash:
                            try:
                                project_tests.record_failure(cfg, run, case, fixture_hash, context, test_artifact)
                                keep_fixture = True
                                exc.retry_id = run.id
                            except (OSError, ValueError, RuntimeError) as reason:
                                run.record['retry_unavailable'] = str(reason)
                        if not keep_fixture and run.record.get('retry_unavailable'):
                            exc.retry_unavailable = run.record['retry_unavailable']
                        raise
                    finally:
                        if not keep_fixture:
                            fixture.unlink(missing_ok=True)
            if action=='release':
                if kind!='external':
                    artifact=run.folder/'release.cf'
                    stage('export',lambda:platform('export',['/DumpCfg "'+str(artifact)+'"']+extension))
                target=Path(cfg['release_target']);target.parent.mkdir(parents=True,exist_ok=True)
                run.pending.append((str(artifact),str(target)))
                stage('publish-local',lambda:run.publish() or 0)
            status='ok'
            return {'status':'ok','run_id':run.id,'artifacts':str(run.folder),'timing':str(journal),
                    'performed':[s['name'] for s in run.record['stages']]}
        finally:
            try:
                if run:run.finish('succeeded' if status=='ok' else 'failed')
            finally:
                if owns_journal:timing.finish(journal,status)


def document_files_list(cfg):
    files = cfg.get('load_files', [])
    return files if isinstance(files, list) else []


def document_files(cfg):
    if cfg.get('validate_documents'):
        return None
    return document_files_list(cfg)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['doctor','lint','preflight','edt-watch','plan','check','test','release','diagnose'])
    p.add_argument('--config',required=True,type=Path)
    p.add_argument('--journal', type=Path, help='Existing task journal to join')
    p.add_argument('--parent', help='Active parent stage in that journal')
    p.add_argument('--after', help='Finished predecessor in that journal')
    p.add_argument('--cache-dir', type=Path, help='Optional offline preflight BSL cache, outside dump')
    p.add_argument('--stop-file', type=Path, help='Stop edt-watch when this file is created')
    p.add_argument('--verbose', action='store_true', help='Pretty-print full JSON diagnostics')
    p.add_argument('--retry-failed', metavar='RUN_ID', help='Repeat only the recorded failed test on its isolated fixture')
    p.add_argument('--log', type=Path, help='Existing Designer /Out log for diagnose')
    p.add_argument('--stage', choices=['load','load-update','modules','config-contexts','update','build'],
                   help='Native operation which produced the diagnostic')
    args=p.parse_args()
    if args.retry_failed and args.action != 'test':
        p.error('--retry-failed applies only to test')
    if args.action == 'diagnose' and (not args.log or not args.stage):
        p.error('diagnose requires --log and --stage')
    if args.action != 'diagnose' and (args.log or args.stage):
        p.error('--log and --stage apply only to diagnose')
    if not args.journal and (args.parent or args.after):
        p.error('--parent and --after require --journal')
    if args.cache_dir and args.action != 'preflight':
        p.error('--cache-dir applies only to preflight')
    if args.stop_file and args.action != 'edt-watch':
        p.error('--stop-file applies only to edt-watch')
    if args.journal and args.action == 'edt-watch':
        p.error('edt-watch reports each revision separately, without a task journal')
    scope = None
    outcome = 'failed'
    try:
        cfg=read_config(args.config)
        if args.action == 'edt-watch':
            try:
                watch_project(cfg, args.stop_file, args.verbose)
            except KeyboardInterrupt:
                pass
            return 0
        if args.journal:
            folder = Path(cfg['_project']) / '.platform' / 'task-timings'
            if args.journal.resolve().parent != folder.resolve():
                raise ValueError('Use the task timing journal of this project')
            node = {'diagnose':'analysis.doctor','lint':'platform.lint', 'preflight':'platform.lint', 'plan':'analysis.doctor','doctor':'analysis.doctor',
                    'release':'release', 'test':'evidence', 'check':'platform'}[args.action]
            scope = timing.begin(args.journal, args.action, args.parent, node=node, after=args.after)
        if args.action == 'diagnose':
            result = designer_diagnostics.diagnose(args.log, args.stage, cfg.get('configuration_kind'))
        elif args.retry_failed:
            validate_settings(cfg)
            with project_lock(cfg['_project'], cfg['work']), base_lease(cfg['_project'], cfg['test_ib']):
                result = project_tests.retry(cfg, args.retry_failed)
            outcome = result['status']
            print(json.dumps(result, ensure_ascii=False))
            return result['exit_code']
        elif args.action=='doctor':result=doctor(cfg)
        elif args.action=='preflight':
            if not cfg.get('dump'):
                raise ValueError('Missing setting: dump')
            result=lint_dump.evaluate(cfg['dump'], cfg.get('lint_baseline'), cache_dir=args.cache_dir,
                                      configuration_kind=cfg.get('configuration_kind'), document_files=document_files(cfg))
            outcome = 'failed' if result['exit_code'] else 'ok'
            print(json.dumps(result, ensure_ascii=False, indent=2 if args.verbose else None))
            return result['exit_code']
        elif args.action=='lint':
            code = lint_dump.lint(cfg['dump'],cfg.get('lint_baseline'))
            outcome = 'failed' if code else 'ok'
            if code and scope:
                timing.signal(args.journal, scope, 'warning', 'Линт вернул код '+str(code))
            return code
        else:result=execute(cfg,args.action,journal=args.journal,parent=scope)
        outcome = 'ok'
        print(json.dumps(result,ensure_ascii=False,indent=2 if args.verbose else None));return 0
    except StageError as exc:
        details = {'status':'failed', 'error':str(exc), 'artifacts':str(exc.artifacts)}
        if exc.stage == 'static':
            details['errors'] = json.loads((exc.artifacts/'static.json').read_text(encoding='utf-8'))['errors']
        else:
            log = exc.artifacts / (exc.stage + '.log')
            if log.is_file():
                if exc.stage in ('load','load-update','build','modules','config-contexts','update'):
                    details.update(designer_diagnostics.diagnose(log, exc.stage, cfg.get('configuration_kind')))
                else:
                    details['log'] = str(log)
            details['stage'] = exc.stage
        if getattr(exc, 'retry_id', None):
            details['retry_run_id'] = exc.retry_id
            details['next_action'] = 'После исправления теста: test --config <профиль> --retry-failed ' + exc.retry_id
        elif getattr(exc, 'retry_unavailable', None):
            details['retry_unavailable'] = exc.retry_unavailable
        print(json.dumps(details, ensure_ascii=False), file=sys.stderr);return 1
    except (OSError,ValueError,RuntimeError,ET.ParseError) as exc:
        code = 2 if args.action in ('preflight', 'edt-watch') else 1
        print(json.dumps({'status':'failed', 'exit_code':code, 'error':str(exc)},ensure_ascii=False),file=sys.stderr)
        return code
    finally:
        if scope: timing.end(args.journal, scope, outcome)
if __name__=='__main__':sys.exit(main())
