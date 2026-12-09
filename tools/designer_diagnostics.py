"""Classify the first substantive Designer failure without changing the database."""
import re
from pathlib import Path
from designer_lib import load_rejections


LOAD_STAGES = {'load', 'load-update'}
ERROR = re.compile(r'\b(?:ошибка|исключение|error|exception|неизвестное имя типа)\b', re.I)
PARENT = re.compile(r'нельзя\s+добавлять\s+объекты\s+метаданных\s+без\s+загрузки\s+родительского\s+объекта', re.I)
FORM = re.compile(r'(?:CommonForms[/\\]|[/\\]Forms[/\\]).*?[/\\]Ext[/\\]Form\.xml\b', re.I)
CASE = 'cases/117-extension-parent-load/lessons.md'
COMPILER = re.compile(r'переменная не определена|процедура или функция с указанным именем не определена', re.I)


def diagnose(path, stage, kind):
    path = Path(path)
    with path.open('rb') as raw:
        bom = raw.read(2)
    encoding = 'utf-16' if bom in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
    with path.open(encoding=encoding, errors='replace') as stream:
        first = ''
        context = []
        for line in stream:
            line = line.strip()
            if not line:
                continue
            if not first:
                first = line
            starts = ERROR.search(line) or PARENT.search(line) or COMPILER.search(line) or load_rejections(line)
            if context and starts and not line.casefold().startswith(('по причине', 'caused by')):
                break
            if context or starts:
                context.append(line[:1200])
                if len(context) == 6:
                    break
    lines = context or ([first[:1200]] if first else [])
    details = {'stage': stage, 'log': str(path), 'diagnostics': lines, 'code': 'unclassified'}
    message = ' '.join(lines)
    if stage in ('modules', 'config-contexts') and COMPILER.search(message):
        details.update(code='bsl-undefined-symbol',
            next_action='Откройте модуль и позицию из сообщения. Проверьте объявление имени и его доступность в указанном контексте компиляции.')
    if stage not in LOAD_STAGES:
        return details
    if PARENT.search(message):
        details.update(code='metadata-parent-required', case=CASE,
            next_action='Включите XML владельца в -listFile. Для новых объектов верхнего уровня это Configuration.xml. Сверьте его состав с выгрузкой именно этой ИБ.')
    elif kind == 'extension' and 'xdto' in message.casefold() and FORM.search(message):
        details.update(code='extension-form-xdto', case=CASE,
            next_action='Сверьте форму с исходной выгрузкой. Если та же ошибка повторяется без правок на заимствованной форме, используйте выборочное /MergeCfg -Extension на свежей копии. Проверьте UUID и обратную выгрузку.')
    elif load_rejections(message):
        details.update(code='metadata-load-rejected',
            next_action='Проверьте указанное в журнале свойство, тип или ограничение версии в XML относительно целевой базы. После исправления сверьте обратную выгрузку.')
    return details
