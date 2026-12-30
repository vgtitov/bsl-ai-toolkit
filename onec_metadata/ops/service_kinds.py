"""Подписка на событие и регламентное задание: свойства при `object add` и состав источников подписки.

Каркас объекта — эталон EDT (`templates/objects`), здесь только то, чем эти виды отличаются от прочих:
- подписка: источники (типы объектов), событие, обработчик;
- регламентное задание: метод, описание, ключ, использование, предопределённость, перезапуск при
  аварии и, по желанию, расписание «каждые N секунд» (файл `Schedule.schedule` / `Ext/Schedule.xml`).

Ссылки проверяются так же, как их проверяет EDT при `modify_metadata`: обработчик и метод — экспортная
процедура существующего общего модуля проекта; источник — объект, который есть в проекте (в расширении
объект типовой сначала заимствуют). Формат источников и расписания — по корпусу типовой ERP 2.5 (EDT) и
выгрузке Конфигуратора: MCP EDT 2.15 источник подписки не задаёт, а имя метода пишет без `CommonModule.`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

from onec_metadata.ops import OpPreconditionError

# Событие подписки: английское имя (как в .mdo/.xml) и русское (как в Конфигураторе)
EVENTS = {
    "BeforeWrite": "ПередЗаписью", "OnWrite": "ПриЗаписи", "BeforeDelete": "ПередУдалением",
    "Posting": "ОбработкаПроведения", "UndoPosting": "ОбработкаУдаленияПроведения",
    "FillCheckProcessing": "ОбработкаПроверкиЗаполнения", "Filling": "ОбработкаЗаполнения",
    "OnCopy": "ПриКопировании", "OnSetNewNumber": "ПриУстановкеНовогоНомера",
    "OnSetNewCode": "ПриУстановкеНовогоКода", "FormGetProcessing": "ОбработкаПолученияФормы",
    "PresentationGetProcessing": "ОбработкаПолученияПредставления",
    "PresentationFieldsGetProcessing": "ОбработкаПолученияПолейПредставления",
    "ChoiceDataGetProcessing": "ОбработкаПолученияДанныхВыбора",
    "OnSendDataToSlave": "ПриОтправкеДанныхПодчиненному", "OnSendDataToMaster": "ПриОтправкеДанныхГлавному",
    "OnReceiveDataFromSlave": "ПриПолученииДанныхОтПодчиненного",
    "OnReceiveDataFromMaster": "ПриПолученииДанныхОтГлавного",
    "OnSendNodeDataToSlave": "OnSendNodeDataToSlave",       # есть в корпусе ERP; русское имя не сверено
}
_EVENT_ALIASES = {k.lower(): k for k in EVENTS} | {v.lower(): k for k, v in EVENTS.items()}

# Тип источника → каталог объекта в проекте (None — не проверяем наличие)
SOURCE_DIRS = {
    "CatalogObject": "Catalogs", "CatalogManager": "Catalogs",
    "DocumentObject": "Documents", "DocumentManager": "Documents",
    "InformationRegisterRecordSet": "InformationRegisters", "InformationRegisterManager": "InformationRegisters",
    "AccumulationRegisterRecordSet": "AccumulationRegisters", "AccumulationRegisterManager": "AccumulationRegisters",
    "AccountingRegisterRecordSet": "AccountingRegisters", "AccountingRegisterManager": "AccountingRegisters",
    "CalculationRegisterRecordSet": "CalculationRegisters", "CalculationRegisterManager": "CalculationRegisters",
    "ConstantValueManager": "Constants",
    "ExchangePlanObject": "ExchangePlans", "ExchangePlanManager": "ExchangePlans",
    "ChartOfCharacteristicTypesObject": "ChartsOfCharacteristicTypes",
    "ChartOfCharacteristicTypesManager": "ChartsOfCharacteristicTypes",
    "ChartOfAccountsObject": "ChartsOfAccounts", "ChartOfAccountsManager": "ChartsOfAccounts",
    "ChartOfCalculationTypesObject": "ChartsOfCalculationTypes",
    "ChartOfCalculationTypesManager": "ChartsOfCalculationTypes",
    "BusinessProcessObject": "BusinessProcesses", "BusinessProcessManager": "BusinessProcesses",
    "TaskObject": "Tasks", "TaskManager": "Tasks",
    "SequenceRecordSet": "Sequences", "DocumentJournalManager": "DocumentJournals",
    "DefinedType": "DefinedTypes", "RecalculationRecordSet": None,
}
_SOURCE_RU = {
    "СправочникОбъект": "CatalogObject", "СправочникМенеджер": "CatalogManager",
    "ДокументОбъект": "DocumentObject", "ДокументМенеджер": "DocumentManager",
    "РегистрСведенийНаборЗаписей": "InformationRegisterRecordSet",
    "РегистрНакопленияНаборЗаписей": "AccumulationRegisterRecordSet",
    "РегистрБухгалтерииНаборЗаписей": "AccountingRegisterRecordSet",
    "РегистрРасчетаНаборЗаписей": "CalculationRegisterRecordSet",
    "КонстантаМенеджерЗначения": "ConstantValueManager", "ПланОбменаОбъект": "ExchangePlanObject",
    "ПланВидовХарактеристикОбъект": "ChartOfCharacteristicTypesObject", "ПланСчетовОбъект": "ChartOfAccountsObject",
    "ПланВидовРасчетаОбъект": "ChartOfCalculationTypesObject", "БизнесПроцессОбъект": "BusinessProcessObject",
    "ЗадачаОбъект": "TaskObject", "ОпределяемыйТип": "DefinedType",
}
_SOURCE_ALIASES = {k.lower(): k for k in SOURCE_DIRS} | {k.lower(): v for k, v in _SOURCE_RU.items()}
_IDENT = r"[^\W\d]\w*"

# Перезапуск при аварии: EDT не пишет 0; новое задание в IDE — 3 раза через 10 секунд
JOB_PROPS = {  # параметр → (свойство EDT, умолчание, которое EDT не пишет)
    "method": ("methodName", ""), "description": ("description", ""), "key": ("key", ""),
    "use": ("use", "false"), "predefined": ("predefined", "false"),
    "restart_count": ("restartCountOnFailure", "0"), "restart_interval": ("restartIntervalOnFailure", "0"),
}


@dataclass
class Subscription:
    sources: list[str] = field(default_factory=list)
    event: str = ""
    handler: str = ""


@dataclass
class Job:
    method: str = ""
    description: str | None = None
    key: str | None = None
    use: bool | None = None
    predefined: bool | None = None
    restart_count: int | None = None
    restart_interval: int | None = None
    repeat_seconds: int | None = None


# ---------- проверки ссылок ----------

def normalize_source(token: str) -> str:
    m = re.fullmatch(rf"\s*({_IDENT})\s*\.\s*({_IDENT})\s*", token or "")
    if not m:
        raise OpPreconditionError(f"источник '{token}': ожидается Тип.Имя, например DocumentObject.ЗаказКлиента")
    kind = _SOURCE_ALIASES.get(m.group(1).lower())
    if not kind:
        raise OpPreconditionError(f"источник '{token}': тип {m.group(1)} не знаю; допустимо "
                                  + ", ".join(sorted(SOURCE_DIRS)))
    return f"{kind}.{m.group(2)}"


def normalize_event(event: str) -> str:
    e = _EVENT_ALIASES.get((event or "").strip().lower())
    if not e:
        raise OpPreconditionError(f"событие '{event}' не знаю; допустимо: " + ", ".join(EVENTS))
    return e


def _module_text(root: Path, fmt: str, module: str) -> str | None:
    base = root / "CommonModules" / module
    exists = (base / f"{module}.mdo").is_file() if fmt == "edt" else (root / "CommonModules" / f"{module}.xml").is_file()
    if not exists:
        return None
    bsl = base / "Module.bsl" if fmt == "edt" else base / "Ext" / "Module.bsl"
    return bsl.read_bytes().decode("utf-8-sig", errors="replace") if bsl.is_file() else ""


def normalize_method(root: Path, fmt: str, value: str, what: str) -> str:
    """`[CommonModule.|ОбщийМодуль.]Модуль.Процедура` → `CommonModule.Модуль.Процедура`, если процедура есть
    и экспортная (как требует EDT: иначе платформа узнает об ошибке только при обновлении ИБ)."""
    parts = [x.strip() for x in (value or "").split(".")]
    if len(parts) == 3 and parts[0].lower() in ("commonmodule", "общиймодуль"):
        parts = parts[1:]
    if len(parts) != 2 or not all(re.fullmatch(_IDENT, x) for x in parts):
        raise OpPreconditionError(f"{what} '{value}': ожидается ОбщийМодуль.Процедура")
    module, proc = parts
    text = _module_text(root, fmt, module)
    if text is None:
        raise OpPreconditionError(f"{what}: общего модуля {module} нет в проекте")
    rx = rf"(?im)^\s*(?:Процедура|Функция|Procedure|Function)\s+{re.escape(proc)}\s*\([^)]*\)\s*(?:Экспорт|Export)\b"
    if not re.search(rx, text):
        raise OpPreconditionError(f"{what}: в модуле {module} нет экспортной процедуры {proc} — "
                                  "сначала напиши её (Процедура … Экспорт), потом привязывай")
    return f"CommonModule.{module}.{proc}"


def check_source_exists(root: Path, fmt: str, source: str) -> None:
    kind, name = source.split(".")
    d = SOURCE_DIRS[kind]
    if d is None:
        return
    path = root / d / name / f"{name}.mdo" if fmt == "edt" else root / d / f"{name}.xml"
    if not path.is_file():
        raise OpPreconditionError(f"источник {source}: объекта нет в проекте ({d}/{name}) — в расширении "
                                  "сначала заимствуй его (object adopt)")


# ---------- подписка ----------

def _type_id(root: Path, source: str) -> str:
    """TypeId сгенерированного типа источника в выгрузке Конфигуратора; '~' (в конец), если не найден."""
    kind, name = source.split(".")
    d = SOURCE_DIRS[kind]
    path = root / d / f"{name}.xml" if d else None
    if not path or not path.is_file():
        return "~"
    m = re.search(rf'<xr:GeneratedType name="{re.escape(source)}"[^>]*>\s*<xr:TypeId>([0-9a-f-]+)<',
                  path.read_bytes().decode("utf-8-sig"))
    return m.group(1) if m else "~"


def order_sources(root: Path, fmt: str, sources: list[str]) -> list[str]:
    """Конфигуратор хранит источники подписки как платформа: сначала типы (`v8:Type`), потом определяемые типы
    (`v8:TypeSet`), внутри каждой группы — по возрастанию TypeId строкой (проверено загрузкой и выгрузкой ibcmd
    8.3.27: порядок добавления и имена не влияют). EDT — в порядке добавления."""
    if fmt != "cfg":
        return sources
    return sorted(sources, key=lambda s: (s.startswith("DefinedType."), _type_id(root, s)))


def _sources_edt(sources: list[str]) -> str:
    return "  <source>\n" + "".join(f"    <types>{escape(s)}</types>\n" for s in sources) + "  </source>\n"


def _sources_cfg(sources: list[str]) -> str:
    rows = "".join(f"\t\t\t\t<v8:{'TypeSet' if s.startswith('DefinedType.') else 'Type'}>cfg:{escape(s)}"
                   f"</v8:{'TypeSet' if s.startswith('DefinedType.') else 'Type'}>\n" for s in sources)
    return f"\t\t\t<Source>\n{rows}\t\t\t</Source>\n"


def prepare_subscription(root: Path, fmt: str, sub: Subscription) -> Subscription:
    if not sub.sources:
        raise OpPreconditionError("подписка: укажи хотя бы один --source")
    sources = []
    for s in sub.sources:
        s = normalize_source(s)
        check_source_exists(root, fmt, s)
        if s in sources:
            raise OpPreconditionError(f"источник {s} указан дважды")
        sources.append(s)
    return Subscription(order_sources(root, fmt, sources), normalize_event(sub.event),
                        normalize_method(root, fmt, sub.handler, "обработчик"))


def fill_subscription(text: str, fmt: str, sub: Subscription) -> str:
    if fmt == "edt":
        new = _sources_edt(sub.sources) + f"  <event>{sub.event}</event>\n  <handler>{escape(sub.handler)}</handler>\n"
        text, n = re.subn(r"^  <source/>\n", lambda _: new, text, count=1, flags=re.M)
    else:
        text, n = re.subn(r"^\t\t\t<Source/>\n", lambda _: _sources_cfg(sub.sources), text, count=1, flags=re.M)
        text = _cfg_set(text, "Event", sub.event)
        text = _cfg_set(text, "Handler", sub.handler)
    if not n:
        raise OpPreconditionError("эталон подписки: нет пустого блока источников — переснять эталоны")
    return text


def _read_sources(text: str, fmt: str) -> list[str]:
    if fmt == "edt":
        m = re.search(r"^  <source>\n(.*?)^  </source>\n", text, re.M | re.S)
        return re.findall(r"^    <types>([^<]+)</types>", m.group(1), re.M) if m else []
    m = re.search(r"^\t\t\t<Source>\n(.*?)^\t\t\t</Source>\n", text, re.M | re.S)
    return re.findall(r"<v8:Type(?:Set)?>cfg:([^<]+)</v8:Type(?:Set)?>", m.group(1)) if m else []


def _write_sources(text: str, fmt: str, sources: list[str]) -> str:
    if fmt == "edt":
        block = _sources_edt(sources)
        text, n = re.subn(r"^  <source>\n.*?^  </source>\n|^  <source/>\n", lambda _: block, text,
                          count=1, flags=re.M | re.S)
    else:
        block = _sources_cfg(sources)
        text, n = re.subn(r"^\t\t\t<Source>\n.*?^\t\t\t</Source>\n|^\t\t\t<Source/>\n", lambda _: block, text,
                          count=1, flags=re.M | re.S)
    if not n:
        raise OpPreconditionError("у подписки не найден блок источников")
    return text


def change_sources(path: Path, root: Path, fmt: str, add: list[str], remove: list[str]) -> list[str]:
    """Добавить/убрать источники существующей подписки. Возвращает итоговый список."""
    raw = path.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    if "<objectBelonging>Adopted" in text or "<ObjectBelonging>Adopted" in text:
        raise OpPreconditionError("подписка заимствованная — её источники меняют в основной конфигурации")
    nl = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    cur = _read_sources(text, fmt)
    for s in remove:
        s = normalize_source(s)
        if s not in cur:
            raise OpPreconditionError(f"источника {s} у подписки нет; есть: {', '.join(cur) or '—'}")
        cur.remove(s)
    for s in add:
        s = normalize_source(s)
        if s in cur:
            raise OpPreconditionError(f"источник {s} у подписки уже есть")
        check_source_exists(root, fmt, s)
        cur.append(s)
    if not cur:
        raise OpPreconditionError("у подписки не останется источников — удали подписку целиком (object delete)")
    cur = order_sources(root, fmt, cur)
    text = _write_sources(text, fmt, cur).replace("\n", nl)
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return cur


# ---------- регламентное задание ----------

def prepare_job(root: Path, fmt: str, job: Job) -> Job:
    for opt in ("restart_count", "restart_interval", "repeat_seconds"):
        v = getattr(job, opt)
        if v is not None and (v < 0 or (opt == "repeat_seconds" and v == 0)):
            raise OpPreconditionError(f"--{opt.replace('_', '-')} {v}: нужно целое больше нуля")
    if job.repeat_seconds is not None and job.repeat_seconds > 86400:
        raise OpPreconditionError("--repeat-seconds: не больше суток (86400)")
    return Job(**{**job.__dict__, "method": normalize_method(root, fmt, job.method, "метод")})


def _job_values(job: Job) -> dict[str, str | None]:
    b = {True: "true", False: "false", None: None}
    return {"method": job.method, "description": job.description, "key": job.key, "use": b[job.use],
            "predefined": b[job.predefined],
            "restart_count": None if job.restart_count is None else str(job.restart_count),
            "restart_interval": None if job.restart_interval is None else str(job.restart_interval)}


def fill_job(text: str, fmt: str, job: Job, set_edt_prop) -> str:
    """`set_edt_prop(text, tag, value, default)` — общий помощник object.py (место по порядку эталонов)."""
    for opt, value in _job_values(job).items():
        if value is None:
            continue                                     # не задано — как в эталоне IDE
        tag, default = JOB_PROPS[opt]
        if fmt == "edt":
            text = set_edt_prop(text, tag, escape(value), default)
        else:
            text = _cfg_set(text, tag[0].upper() + tag[1:], value)
    return text


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def schedule(fmt: str, repeat_seconds: int) -> tuple[str, str]:
    """(путь относительно каталога объекта, текст) — ежедневно, каждые N секунд, как в корпусе."""
    if fmt == "edt":
        body = ("".join(f"  <weekDays>{d}</weekDays>\n" for d in _DAYS)
                + "".join(f"  <months>{m}</months>\n" for m in _MONTHS))
        return "Schedule.schedule", (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<schedule:Schedule xmlns:schedule="http://g5.1c.ru/v8/dt/schedule" beginDate="0001-01-01" '
            'endDate="0001-01-01" daysRepeatPeriod="1" beginTime="00:00:00" endTime="00:00:00" '
            f'completionTime="00:00:00" repeatPeriodInDay="{repeat_seconds}" weeksPeriod="1">\n'
            f"{body}</schedule:Schedule>\n")
    return "Ext/Schedule.xml", (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<JobSchedule xmlns="http://v8.1c.ru/8.3/xcf/extrnprops" xmlns:ent="http://v8.1c.ru/8.1/data/enterprise" '
        'xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'version="2.20">\n'
        '\t<Schedule BeginDate="0001-01-01" EndDate="0001-01-01" BeginTime="00:00:00" EndTime="00:00:00" '
        'CompletionTime="00:00:00" CompletionInterval="0" '
        f'RepeatPeriodInDay="{repeat_seconds}" RepeatPause="0" WeekDayInMonth="0" DayInMonth="0" '
        'WeeksPeriod="1" DaysRepeatPeriod="1">\n'
        "\t\t<ent:WeekDays>1 2 3 4 5 6 7</ent:WeekDays>\n"
        "\t\t<ent:Months>1 2 3 4 5 6 7 8 9 10 11 12</ent:Months>\n"
        "\t</Schedule>\n"
        "</JobSchedule>")


def handler_of(text: str) -> str:
    """Обработчик подписки / метод задания из файла объекта (для подсказки при удалении)."""
    m = re.search(r"<(?:handler|Handler|methodName|MethodName)>([^<]+)<", text)
    return m.group(1) if m else ""


def _cfg_set(text: str, tag: str, value: str) -> str:
    new = f"<{tag}>{escape(value)}</{tag}>" if value != "" else f"<{tag}/>"
    text, n = re.subn(rf"<{tag}/>|<{tag}>[^<]*</{tag}>", lambda _: new, text, count=1)
    if not n:
        raise OpPreconditionError(f"эталон: нет свойства {tag}")
    return text
