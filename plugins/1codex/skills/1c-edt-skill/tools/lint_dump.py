# -*- coding: utf-8 -*-
"""Линт XML-выгрузки Конфигуратора без платформы (за секунды, до минутной загрузки; case 092).

Модули `.bsl` — edt_lib.check_bsl (директивы, клиентские методы на сервере, кавычки и ключевые слова в запросах…),
тексты запросов динамических списков форм (`<QueryText>` в Form.xml) — designer_lib.check_query, не ключевые
параметры формы в клиентском коде — designer_lib.check_form_params. Замечания к
унаследованному коду, который компилируется и работает, кладутся в базовый список (без номеров строк — они плывут
при правках) — показываются только НОВЫЕ. Код 1 — есть новые замечания.

  python tools/lint_dump.py <каталог выгрузки> [--baseline <файл>] [--remember]
  --baseline  файл известных замечаний (по умолчанию <каталог выгрузки>/../lint_baseline.txt)
  --remember  записать текущие замечания в базовый список (один раз на унаследованную конфигурацию)

Встраивать первым шагом команды загрузки проекта: ошибка запроса видна за секунду, а не после загрузки в базу.
"""
import argparse
from collections import Counter
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
from xml.etree.ElementTree import ParseError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import designer_lib as dl  # noqa: E402
import bsl_checks as edt_lib  # noqa: E402


def problems(dump):
    """Legacy fragment API. A structural error is reported before BSL analysis."""
    from check_designer import inspect_dump
    files, structural = inspect_dump(dump, require_root=False)
    if structural:
        raise ValueError('\n'.join(structural))
    return _findings(Path(dump), files, None)


def _findings(root, files, cache, common_calls=None):
    result = []
    for path in files:
        relative = str(path.relative_to(root))
        if path.suffix.lower() == '.bsl':
            module = dl.read(path)
            if common_calls is not None:
                common_calls.add(path.relative_to(root), module)
            form = os.sep + 'Forms' + os.sep in os.sep + str(path)
            issues = (cache.check(relative, module, form) if cache is not None
                      else edt_lib.check_bsl(module, is_form_module=form))
            messages = [issue for issue in issues if not str(issue).startswith('предупреждение')]
            form_xml = path.parent.parent / 'Form.xml'
            if form and path.name == 'Module.bsl' and form_xml.is_file():
                messages.extend(dl.check_form_params(module, dl.read(form_xml)))
        elif path.name == 'Form.xml':
            messages = []
            for match in re.finditer(r'<QueryText>(.*?)</QueryText>', dl.read(path), re.S):
                query = match[1].replace('&amp;', '&').replace('&quot;', '"').replace('&lt;', '<').replace('&gt;', '>')
                messages.extend(dl.check_query(query))
        else:
            continue
        result.extend(f'{relative} — {issue}' for issue in messages)
    if common_calls is not None:
        result.extend(common_calls.findings())
    return result


def key(problem):
    return re.sub(r'строка \d+: ', '', problem)


def _filter(dump, все, baseline, remember):
    lines_by_path = {}

    def identity(problem):
        stable = key(problem).replace('\\', '/')
        match = re.search(r'строка (\d+): ', problem)
        context = ''
        if match:
            relative = problem.split(' — ', 1)[0]
            if relative not in lines_by_path:
                lines_by_path[relative] = (Path(dump)/relative).read_text(encoding='utf-8-sig').splitlines()
            lines = lines_by_path[relative]
            n = int(match[1]) - 1
            if n < len(lines): context = hashlib.sha256(lines[n].strip().encode('utf-8')).hexdigest()
        return stable, context
    if remember:
        with io.open(baseline, 'w', encoding='utf-8') as f:
            entries = [{'key': k, 'context': c, 'count': count} for (k, c), count in sorted(Counter(map(identity, все)).items())]
            json.dump({'schema_version': 2, 'entries': entries}, f, ensure_ascii=False, indent=2)
            f.write('\n')
        return [], len(все)
    известные = Counter()
    legacy = False
    if os.path.exists(baseline):
        with io.open(baseline, encoding='utf-8') as f:
            raw = f.read()
        if raw.lstrip().startswith('{'):
            try:
                data = json.loads(raw)
                if data['schema_version'] != 2: raise ValueError('Unsupported baseline schema')
                for row in data['entries']:
                    if type(row['count']) is not int or row['count'] < 1: raise ValueError('Invalid baseline count')
                    известные[(row['key'], row['context'])] += row['count']
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError('некорректный baseline: ' + str(exc)) from exc
        else:
            legacy = True
            известные.update((s.replace('\\', '/'), '') for s in raw.splitlines() if s)
    новые = []
    for problem in все:
        k = (key(problem).replace('\\', '/'), '') if legacy else identity(problem)
        if известные[k] > 0: известные[k] -= 1
        else: новые.append(problem)
    return новые, len(все) - len(новые)


def evaluate(dump, baseline=None, *, require_root=True, cache_dir=None, remember=False, configuration_kind=None,
             document_files=()):
    """Run structural and semantic checks on the same inventory, with no DB access."""
    from check_designer import inspect_dump
    from lint_cache import ModuleCache
    from common_module_calls import CommonModuleCalls
    root = Path(dump)
    baseline = baseline or root.resolve().parent / 'lint_baseline.txt'
    result = {'gate': 'static', 'files': 0, 'known': 0}
    try:
        files, errors = inspect_dump(root, require_root=require_root)
        result['files'] = len(files)
        if errors:
            return dict(result, status='failed', exit_code=2, errors=errors)
        cache = ModuleCache(cache_dir, root) if cache_dir is not None else None
        calls = CommonModuleCalls(root) if require_root and configuration_kind not in ('extension', 'external') else None
        findings = _findings(root, files, cache, calls)
        if require_root:
            from xml_diagnostics import root_findings, document_findings
            findings.extend(root_findings(root))
            selected = files if document_files is None else [root / f for f in document_files]
            findings.extend(document_findings(root, selected))
        new, result['known'] = _filter(root, findings, baseline, remember)
        if cache is not None:
            cache.save()
            result['cache'] = {'reused': cache.hits, 'analyzed': cache.analyzed}
            if cache.warning:
                result['cache']['warning'] = cache.warning
        return dict(result, status='failed' if new else 'ok', exit_code=int(bool(new)), errors=new)
    except (OSError, ValueError, ParseError) as exc:
        return dict(result, status='failed', exit_code=2, errors=[str(exc)])


def lint(dump, baseline=None, remember=False):
    result = evaluate(dump, baseline, require_root=False, remember=remember)
    for message in result['errors']:
        print(message)
    if remember and not result['exit_code']:
        print('линт: в базовый список записано %d замечаний' % result['known'])
    else:
        print('линт: новых замечаний %d (известных: %d)' % (len(result['errors']), result['known']))
    return result['exit_code']


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('dump')
    a.add_argument('--baseline')
    a.add_argument('--remember', action='store_true')
    о = a.parse_args()
    sys.exit(lint(о.dump, о.baseline, о.remember))
