"""Run the same offline acceptance checks in a checkout and an installed skill."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]


def run(jobs=4):
    commands=[('regression',['-m','unittest','discover','-s','tools/workflow/tests','-v']),
        ('skill-sync',['-m','unittest','discover','-s','tests','-p','test_skill_sync.py','-v']),
        ('links',['tools/check_links.py']),('cases',['tools/cases_sync.py','проверить']),
        ('catalog',['tools/case_catalog.py','check']),('legacy-sandbox',['tools/check_project.py','tests/sandbox']),
        ('designer-fixture',['tools/check_designer.py','tests/designer/fixtures/configuration']),
        ('designer-lint',['tools/lint_dump.py','tests/designer/fixtures/configuration']),
        ('designer-221-fixture',['tools/check_designer.py','tests/designer/fixtures/configuration-221']),
        ('designer-221-lint',['tools/lint_dump.py','tests/designer/fixtures/configuration-221'])]
    def collect(item):
        label, command = item
        began=time.perf_counter()
        r=subprocess.run([sys.executable,*command],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',
                         env={**os.environ,'PYTHONUTF8':'1'})
        return {'name':label,'exit_code':r.returncode,'seconds':time.perf_counter()-began,'stdout':r.stdout,'stderr':r.stderr}
    with ThreadPoolExecutor(max_workers=min(jobs,len(commands))) as pool:
        checks=list(pool.map(collect,commands))
    return {'status':'PASS' if all(c['exit_code']==0 for c in checks) else 'FAIL','checks':checks,
            'scope':'Offline tests only; 1C/COM/UI acceptance is separate.'}


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path)
    p.add_argument('--jobs',type=int,default=4)
    p.add_argument('--verbose',action='store_true')
    args=p.parse_args()
    if args.jobs < 1: p.error('--jobs must be positive')
    result=run(args.jobs)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    failed=[c for c in result['checks'] if c['exit_code']]
    print(json.dumps(result if args.verbose else {'status':result['status'],'checks':len(result['checks']),
        'failed':failed, 'report':str(args.output) if args.output else None}, ensure_ascii=False))
    return result['status']!='PASS'
if __name__=='__main__':sys.exit(main())
