"""1c-meta: подписка на событие и регламентное задание (`object add|delete`, `object sources`).

Эталоны каркаса — файлы, которые EDT 2025.2.6.4 создал сам (`fixtures/objects/ide`, тот же прогон
`learn_object_templates.py`). Свойства, которых MCP EDT не задаёт (источник подписки), и имя метода задания
(MCP пишет его без `CommonModule.`) сверены с корпусом типовой ERP 2.5 и выгрузкой Конфигуратора: в .mdo
`<source><types>DocumentObject.X</types></source>`, `<methodName>CommonModule.М.П</methodName>`; в XML
`<v8:Type>cfg:…</v8:Type>` и `<v8:TypeSet>cfg:DefinedType.…</v8:TypeSet>`.
"""
import re
import shutil
from pathlib import Path

import pytest

from onec_metadata.ops import OpPreconditionError
from onec_metadata.ops import object as obj
from onec_metadata.ops import service_kinds as sk

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "objects"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MARK = "МаркерЭталона"


def norm(text: str) -> str:
    seen = {}
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    return UUID.sub(lambda m: "U%d" % seen.setdefault(m.group(), len(seen) + 1), text)


def read(p: Path) -> str:
    return p.read_bytes().decode("utf-8")


def project(tmp_path: Path, fmt: str, sk_name: str = "base") -> Path:
    dst = tmp_path / f"{fmt}_{sk_name}"
    shutil.copytree(FIX / "skeleton" / f"{fmt}_{sk_name}", dst)
    return dst


def module_bsl(src: Path, fmt: str, module: str) -> Path:
    d = src / "CommonModules" / module
    return d / "Module.bsl" if fmt == "edt" else d / "Ext" / "Module.bsl"


def prepared(tmp_path, fmt, prefix=""):
    """Проект с общим модулем (экспортные обработчик и метод) и справочником-источником."""
    src = project(tmp_path, fmt, "ext" if prefix else "base")
    obj.add(src, "CommonModule", prefix + "Обработчики", {"ru": "Обработчики"}, context="server")
    obj.add(src, "Catalog", prefix + "Товары", {"ru": "Товары"})
    bsl = module_bsl(src, fmt, prefix + "Обработчики")
    bsl.parent.mkdir(parents=True, exist_ok=True)
    bsl.write_text("Процедура ТоварыПередЗаписью(Источник, Отказ) Экспорт\nКонецПроцедуры\n\n"
                   "Процедура Внутренняя() \nКонецПроцедуры\n\nПроцедура Обмен() Экспорт\nКонецПроцедуры\n",
                   encoding="utf-8-sig")
    return src


def subscription(*sources, event="BeforeWrite", handler="Обработчики.ТоварыПередЗаписью"):
    return sk.Subscription(list(sources), event, handler)


# ---------- каркас = как у EDT ----------

@pytest.mark.parametrize("fmt", ["edt", "cfg"])
@pytest.mark.parametrize("kind", ["EventSubscription", "ScheduledJob"])
def test_template_matches_ide(fmt, kind):
    text = obj.render(obj._template(fmt, "own", kind), fmt, MARK, {"ru": "Маркер синоним"})
    ide = FIX / "ide" / fmt / f"{kind}.{'mdo' if fmt == 'edt' else 'xml'}"
    assert norm(text) == norm(read(ide))


# ---------- подписка ----------

def test_subscription_edt_as_in_corpus(tmp_path):
    src = prepared(tmp_path, "edt")
    path = obj.add(src, "EventSubscription", "ТоварыПередЗаписью", {"ru": "Товары перед записью"},
                   subscription=subscription("CatalogObject.Товары"))
    text = read(path)
    assert ("  <source>\n    <types>CatalogObject.Товары</types>\n  </source>\n"
            "  <event>BeforeWrite</event>\n"
            "  <handler>CommonModule.Обработчики.ТоварыПередЗаписью</handler>\n"
            "</mdclass:EventSubscription>") in text
    manifest = read(src / "Configuration" / "Configuration.mdo")
    lines = re.findall(r"^  <(\w+)>", manifest, re.M)
    # порядок в манифесте, как у EDT: общие модули → подписки → … → справочники
    assert lines.index("commonModules") < lines.index("eventSubscriptions") < lines.index("catalogs")


def test_subscription_cfg_as_in_dump(tmp_path):
    src = prepared(tmp_path, "cfg")
    path = obj.add(src, "ПодпискаНаСобытие", "ТоварыПередЗаписью", {"ru": "Товары перед записью"},
                   subscription=subscription("СправочникОбъект.Товары", event="ПередЗаписью",
                                             handler="ОбщийМодуль.Обработчики.ТоварыПередЗаписью"))
    text = read(path)
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert ("\t\t\t<Source>\n\t\t\t\t<v8:Type>cfg:CatalogObject.Товары</v8:Type>\n\t\t\t</Source>\n"
            "\t\t\t<Event>BeforeWrite</Event>\n"
            "\t\t\t<Handler>CommonModule.Обработчики.ТоварыПередЗаписью</Handler>\n") in text
    manifest = read(src / "Configuration.xml")
    assert manifest.index("<EventSubscription>ТоварыПередЗаписью<") < manifest.index("<Catalog>Товары<")


def test_subscription_defined_type_is_typeset_in_cfg(tmp_path):
    src = prepared(tmp_path, "cfg")
    (src / "DefinedTypes").mkdir()
    (src / "DefinedTypes" / "ВладелецФайлов.xml").write_text("<x/>", encoding="utf-8")
    text = read(obj.add(src, "EventSubscription", "П", {}, subscription=subscription(
        "CatalogObject.Товары", "DefinedType.ВладелецФайлов")))
    assert "<v8:TypeSet>cfg:DefinedType.ВладелецФайлов</v8:TypeSet>" in text
    assert "<v8:Type>cfg:CatalogObject.Товары</v8:Type>" in text


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_subscription_refusals(tmp_path, fmt):
    src = prepared(tmp_path, fmt)

    def add(**kw):
        return obj.add(src, "EventSubscription", "П", {}, subscription=sk.Subscription(**{
            "sources": ["CatalogObject.Товары"], "event": "OnWrite",
            "handler": "Обработчики.ТоварыПередЗаписью", **kw}))

    with pytest.raises(OpPreconditionError, match="нет экспортной процедуры Внутренняя"):
        add(handler="Обработчики.Внутренняя")
    with pytest.raises(OpPreconditionError, match="общего модуля Нет нет"):
        add(handler="Нет.Процедура")
    with pytest.raises(OpPreconditionError, match="заимствуй"):
        add(sources=["DocumentObject.Заказ"])
    with pytest.raises(OpPreconditionError, match="событие 'ПриЧтении'"):
        add(event="ПриЧтении")
    with pytest.raises(OpPreconditionError, match="тип ДокументСсылка"):
        add(sources=["ДокументСсылка.Заказ"])
    with pytest.raises(OpPreconditionError, match="дважды"):
        add(sources=["CatalogObject.Товары", "СправочникОбъект.Товары"])
    with pytest.raises(OpPreconditionError, match="хотя бы один"):
        add(sources=[])
    with pytest.raises(OpPreconditionError, match="только для подписки"):
        obj.add(src, "EventSubscription", "П", {})
    with pytest.raises(OpPreconditionError, match="только для подписки"):
        obj.add(src, "Catalog", "Прочее", {}, subscription=subscription("CatalogObject.Товары"))
    # отказ ничего не оставил
    assert not (src / "EventSubscriptions").exists()


def set_type_id(src: Path, source: str, type_id: str) -> None:
    kind, name = source.split(".")
    f = src / sk.SOURCE_DIRS[kind] / f"{name}.xml"
    text = re.sub(rf'(<xr:GeneratedType name="{source}"[^>]*>\s*<xr:TypeId>)[0-9a-f-]+',
                  lambda m: m.group(1) + type_id, read(f))
    f.write_bytes(text.encode("utf-8"))


def test_cfg_sources_ordered_by_type_id_like_platform(tmp_path):
    """Платформа выгружает источники подписки по возрастанию TypeId сгенерированного типа (строкой), а не по
    имени и не в порядке добавления: проверено загрузкой и выгрузкой ibcmd 8.3.27.1606 (5 источников)."""
    src = prepared(tmp_path, "cfg")
    obj.add(src, "Document", "Заказ", {})
    obj.add(src, "Catalog", "Альфа", {})
    set_type_id(src, "CatalogObject.Товары", "cc1b1bb6-11b4-4a4c-9fb6-e11495ec60fe")
    set_type_id(src, "DocumentObject.Заказ", "24e9739a-ecaa-45a2-a25c-ea4880aba02e")
    set_type_id(src, "CatalogObject.Альфа", "6e0189bc-293e-4d3c-9db9-277bdbdd0cf7")
    path = obj.add(src, "EventSubscription", "П", {}, subscription=subscription("CatalogObject.Товары",
                                                                                "DocumentObject.Заказ"))
    assert sk._read_sources(read(path), "cfg") == ["DocumentObject.Заказ", "CatalogObject.Товары"]
    assert obj.change_sources(src, "П", add=["CatalogObject.Альфа"]) == [
        "DocumentObject.Заказ", "CatalogObject.Альфа", "CatalogObject.Товары"]


def test_edt_sources_keep_given_order(tmp_path):
    src = prepared(tmp_path, "edt")
    obj.add(src, "Document", "Заказ", {})
    path = obj.add(src, "EventSubscription", "П", {}, subscription=subscription("DocumentObject.Заказ",
                                                                                "CatalogObject.Товары"))
    assert sk._read_sources(read(path), "edt") == ["DocumentObject.Заказ", "CatalogObject.Товары"]


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_sources_add_remove_keep_bytes_style(tmp_path, fmt):
    src = prepared(tmp_path, fmt)
    obj.add(src, "Document", "Заказ", {})
    path = obj.add(src, "EventSubscription", "П", {}, subscription=subscription("CatalogObject.Товары"))
    raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")     # как после Windows-выгрузки
    path.write_bytes(raw)
    assert sorted(obj.change_sources(src, "П", add=["ДокументОбъект.Заказ"])) == ["CatalogObject.Товары",
                                                                                  "DocumentObject.Заказ"]
    assert obj.change_sources(src, "П", remove=["CatalogObject.Товары"]) == ["DocumentObject.Заказ"]
    b = path.read_bytes()
    assert b.count(b"\n") == b.count(b"\r\n")
    assert b.startswith(b"\xef\xbb\xbf") == (fmt == "cfg")
    assert "Товары" not in read(path).split("<event>" if fmt == "edt" else "<Event>")[0].split("Source")[-1]
    with pytest.raises(OpPreconditionError, match="уже есть"):
        obj.change_sources(src, "П", add=["DocumentObject.Заказ"])
    with pytest.raises(OpPreconditionError, match="не останется"):
        obj.change_sources(src, "П", remove=["DocumentObject.Заказ"])
    with pytest.raises(OpPreconditionError, match="источника CatalogObject.Товары у подписки нет"):
        obj.change_sources(src, "П", remove=["CatalogObject.Товары"])


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_delete_subscription_reminds_about_handler(tmp_path, fmt, capsys):
    src = prepared(tmp_path, fmt)
    obj.add(src, "EventSubscription", "П", {}, subscription=subscription("CatalogObject.Товары"))
    obj.delete(src, "EventSubscription.П")
    assert not (src / "EventSubscriptions" / ("П" if fmt == "edt" else "П.xml")).exists()
    manifest = read(src / ("Configuration/Configuration.mdo" if fmt == "edt" else "Configuration.xml"))
    assert "EventSubscription" not in manifest.replace("eventSubscriptions", "")
    assert "CommonModule.Обработчики.ТоварыПередЗаписью осталась" in capsys.readouterr().err


def test_delete_refuses_when_code_mentions_subscription(tmp_path):
    src = prepared(tmp_path, "edt")
    obj.add(src, "EventSubscription", "П", {}, subscription=subscription("CatalogObject.Товары"))
    module_bsl(src, "edt", "Обработчики").write_text(
        "Процедура Х() Экспорт\n\tМ = Метаданные.ПодпискиНаСобытия.П;\nКонецПроцедуры\n", encoding="utf-8")
    with pytest.raises(OpPreconditionError, match="есть ссылки"):
        obj.delete(src, "ПодпискаНаСобытие.П")


@pytest.mark.parametrize("code,ref", [
    ("Задание = Метаданные.РегламентныеЗадания.Обмен;", "ScheduledJob.Обмен"),
    ("Метаданные.Справочники.Товары.Имя", "Catalog.Товары"),
    ("Metadata.Catalogs.Товары", "Catalog.Товары"),
])
def test_delete_sees_metadata_collection_references(tmp_path, code, ref):
    src = prepared(tmp_path, "edt")
    obj.add(src, "ScheduledJob", "Обмен", {}, job=sk.Job("Обработчики.Обмен"))
    bsl = module_bsl(src, "edt", "Обработчики")
    bsl.write_text(read(bsl) + f"\nПроцедура Ссылка() Экспорт\n\tХ = {code}\nКонецПроцедуры\n", encoding="utf-8")
    with pytest.raises(OpPreconditionError, match="есть ссылки"):
        obj.delete(src, ref)


def test_subscription_in_extension_with_team_prefix(tmp_path):
    src = prepared(tmp_path, "edt", prefix="мр_")
    with pytest.raises(OpPreconditionError, match="--name-prefix"):
        obj.add(src, "EventSubscription", "дкПодписка", {}, subscription=subscription(
            "CatalogObject.мр_Товары", handler="мр_Обработчики.ТоварыПередЗаписью"))
    path = obj.add(src, "EventSubscription", "дкПодписка", {}, name_prefix="дк", subscription=subscription(
        "CatalogObject.мр_Товары", handler="мр_Обработчики.ТоварыПередЗаписью"))
    assert path.is_file()


# ---------- регламентное задание ----------

def test_job_edt_property_order_as_in_corpus(tmp_path):
    src = prepared(tmp_path, "edt")
    path = obj.add(src, "ScheduledJob", "Обмен", {"ru": "Обмен"}, job=sk.Job(
        "ОбщийМодуль.Обработчики.Обмен", description="Обмен с сайтом", key="ключ", use=False,
        predefined=True, restart_count=1, restart_interval=60))
    tags = re.findall(r"^  <(\w+)>", read(path), re.M)
    assert tags == ["name", "synonym", "methodName", "description", "key", "predefined",
                    "restartCountOnFailure", "restartIntervalOnFailure"]           # use=false EDT не пишет
    text = read(path)
    assert "<methodName>CommonModule.Обработчики.Обмен</methodName>" in text
    assert "<restartIntervalOnFailure>60</restartIntervalOnFailure>" in text
    assert not (path.parent / "Schedule.schedule").exists()


def test_job_defaults_are_ides(tmp_path):
    src = prepared(tmp_path, "edt")
    text = read(obj.add(src, "ScheduledJob", "Обмен", {}, job=sk.Job("Обработчики.Обмен")))
    assert "<use>true</use>" in text and "<restartCountOnFailure>3<" in text and "<predefined>" not in text


def test_job_cfg_values_and_schedule(tmp_path):
    src = prepared(tmp_path, "cfg")
    path = obj.add(src, "ScheduledJob", "Обмен", {"ru": "Обмен"}, job=sk.Job(
        "Обработчики.Обмен", description="Обмен & выгрузка", predefined=True, use=False, repeat_seconds=900))
    text = read(path)
    for line in ("<MethodName>CommonModule.Обработчики.Обмен</MethodName>",
                 "<Description>Обмен &amp; выгрузка</Description>", "<Key/>", "<Use>false</Use>",
                 "<Predefined>true</Predefined>", "<RestartCountOnFailure>3</RestartCountOnFailure>"):
        assert line in text, line
    sched = src / "ScheduledJobs" / "Обмен" / "Ext" / "Schedule.xml"
    s = sched.read_bytes()
    assert s.startswith(b"\xef\xbb\xbf") and b'RepeatPeriodInDay="900"' in s
    assert b"<ent:WeekDays>1 2 3 4 5 6 7</ent:WeekDays>" in s


def test_job_edt_schedule_as_in_corpus(tmp_path):
    src = prepared(tmp_path, "edt")
    path = obj.add(src, "ScheduledJob", "Обмен", {}, job=sk.Job("Обработчики.Обмен", repeat_seconds=1800))
    s = read(path.parent / "Schedule.schedule")
    assert ('beginDate="0001-01-01" endDate="0001-01-01" daysRepeatPeriod="1" beginTime="00:00:00" '
            'endTime="00:00:00" completionTime="00:00:00" repeatPeriodInDay="1800" weeksPeriod="1">') in s
    assert s.count("<weekDays>") == 7 and s.count("<months>") == 12


def test_job_rollback_removes_schedule_when_manifest_fails(tmp_path, monkeypatch):
    src = prepared(tmp_path, "cfg")
    real = obj._write_atomic

    def boom(path, text):
        if path.name == "Configuration.xml":
            raise OSError("диск")
        return real(path, text)

    monkeypatch.setattr(obj, "_write_atomic", boom)
    with pytest.raises(OSError):
        obj.add(src, "ScheduledJob", "Обмен", {}, job=sk.Job("Обработчики.Обмен", repeat_seconds=60))
    assert not (src / "ScheduledJobs" / "Обмен.xml").exists()
    assert not (src / "ScheduledJobs" / "Обмен").exists()


def test_job_refusals(tmp_path):
    src = prepared(tmp_path, "edt")
    with pytest.raises(OpPreconditionError, match="нет экспортной процедуры"):
        obj.add(src, "ScheduledJob", "З", {}, job=sk.Job("Обработчики.Внутренняя"))
    with pytest.raises(OpPreconditionError, match="больше нуля"):
        obj.add(src, "ScheduledJob", "З", {}, job=sk.Job("Обработчики.Обмен", repeat_seconds=0))
    with pytest.raises(OpPreconditionError, match="--method"):
        obj.add(src, "ScheduledJob", "З", {})


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_delete_job_removes_schedule(tmp_path, fmt, capsys):
    src = prepared(tmp_path, fmt)
    obj.add(src, "ScheduledJob", "Обмен", {}, job=sk.Job("Обработчики.Обмен", repeat_seconds=60))
    obj.delete(src, "РегламентноеЗадание.Обмен")
    assert not (src / "ScheduledJobs" / "Обмен").exists()
    assert "Обработчики.Обмен осталась" in capsys.readouterr().err


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
@pytest.mark.parametrize("kind", ["EventSubscription", "ScheduledJob"])
def test_adopt_service_kinds(tmp_path, fmt, kind):
    base = prepared(tmp_path, fmt)
    if kind == "EventSubscription":
        obj.add(base, kind, "Ч", {}, subscription=subscription("CatalogObject.Товары"))
    else:
        obj.add(base, kind, "Ч", {}, job=sk.Job("Обработчики.Обмен"))
    ext = project(tmp_path, fmt, "ext")
    text = read(obj.adopt(ext, base, f"{kind}.Ч"))
    assert "Adopted" in text


# ---------- выгрузка платформы ----------

def platform_project(tmp_path):
    """Проект Конфигуратора с теми же объектами, что в прогоне, давшем эталон `platform_cfg`."""
    src = project(tmp_path, "cfg")
    obj.add(src, "Document", "Заказ", {"ru": "Заказ"})
    obj.add(src, "CommonModule", "ОбработчикиСобытий", {"ru": "Обработчики событий"}, context="server")
    bsl = module_bsl(src, "cfg", "ОбработчикиСобытий")
    bsl.parent.mkdir(parents=True, exist_ok=True)
    bsl.write_text("Процедура ЗаказПриЗаписи(Источник, Отказ) Экспорт\nКонецПроцедуры\n\n"
                   "Процедура ВыгрузкаОстатков() Экспорт\nКонецПроцедуры\n", encoding="utf-8-sig")
    return src


def test_cfg_defined_type_sources_order_equals_platform_export(tmp_path):
    """Эталон `СОпределяемым.xml` — выгрузка платформы (ibcmd 8.3.27.1606) подписки с тремя определяемыми типами
    вперемешку с обычными: сначала `v8:Type`, потом `v8:TypeSet`, в каждой группе — по TypeId, а не по имени
    (Я, М, А) и не в порядке добавления. TypeId объектов — из той же выгрузки."""
    src = platform_project(tmp_path)
    obj.add(src, "Document", "Акт", {"ru": "Акт"})
    obj.add(src, "Catalog", "Товары", {"ru": "Товары"})
    set_type_id(src, "DocumentObject.Акт", "b5af9d82-1c37-4c57-bd60-5c63d3dbeee9")
    set_type_id(src, "CatalogObject.Товары", "ca3db8a8-349b-4b1e-b012-7314a2ed1e92")
    set_type_id(src, "DocumentObject.Заказ", "0bab41c2-44d2-41b7-affe-7b46b9d36276")
    shutil.copytree(FIX / "platform_cfg" / "DefinedTypes", src / "DefinedTypes")
    path = obj.add(src, "EventSubscription", "СОпределяемым", {"ru": "С определяемым"},
                   subscription=sk.Subscription(["DefinedType.МОбъекты", "DocumentObject.Акт", "DefinedType.ЯОбъекты",
                                                 "CatalogObject.Товары", "DefinedType.АОбъекты",
                                                 "DocumentObject.Заказ"], "OnWrite",
                                                "ОбработчикиСобытий.ЗаказПриЗаписи"))
    platform = (FIX / "platform_cfg" / "EventSubscriptions" / "СОпределяемым.xml").read_bytes().decode("utf-8")
    assert norm(read(path)) == norm(platform)
    assert sk._read_sources(read(path), "cfg")[3:] == [
        "DefinedType.ЯОбъекты", "DefinedType.МОбъекты", "DefinedType.АОбъекты"]


def test_cfg_output_equals_platform_export(tmp_path):
    """Эталон `platform_cfg` — выгрузка платформы (ibcmd 8.3.27.1606 `config import` → `config check` →
    `config export`) проекта, который собрал движок. Повторная сборка движком должна совпасть с ней байт в байт,
    кроме uuid."""
    src = platform_project(tmp_path)
    made = {
        "EventSubscriptions/ЗаказПриЗаписи.xml": obj.add(
            src, "EventSubscription", "ЗаказПриЗаписи", {"ru": "Заказ при записи"},
            subscription=sk.Subscription(["DocumentObject.Заказ"], "OnWrite", "ОбработчикиСобытий.ЗаказПриЗаписи")),
        "ScheduledJobs/ВыгрузкаОстатков.xml": obj.add(
            src, "ScheduledJob", "ВыгрузкаОстатков", {"ru": "Выгрузка остатков"},
            job=sk.Job(method="ОбработчикиСобытий.ВыгрузкаОстатков", description="Выгрузка остатков",
                       key="stocks")),
    }
    for rel, path in made.items():
        platform = (FIX / "platform_cfg" / rel).read_bytes()
        assert path.read_bytes().startswith(b"\xef\xbb\xbf") and platform.startswith(b"\xef\xbb\xbf")
        assert norm(read(path)) == norm(platform.decode("utf-8")), rel


def _snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _link_dir(link, target):
    """Ссылка на каталог: junction в Windows (прав администратора не нужно), symlink в остальных."""
    import os
    import subprocess
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_sources_stay_inside_tree(tmp_path, fmt):
    """Недопустимое имя или каталог-ссылка наружу: отказ до записи, вне дерева и в нём ничего не меняется."""
    src = prepared(tmp_path / "in", fmt)
    obj.add(src, "Document", "Заказ", {})
    path = obj.add(src, "EventSubscription", "П", {}, subscription=subscription("CatalogObject.Товары"))
    outside = tmp_path / "out"
    kind_dir = path.parent.parent if fmt == "edt" else path.parent
    # настоящая подписка снаружи: без проверки операция нашла бы её и переписала
    target = outside / path.relative_to(kind_dir)
    target.parent.mkdir(parents=True)
    target.write_bytes(path.read_bytes())
    before = _snapshot(tmp_path)
    for name in ("../../../out/П", "..\\..\\..\\out\\П", str(outside / "П"), "..", "", "П/../П", "П.", "1П", "П:x"):
        with pytest.raises(OpPreconditionError, match="недопустимо"):
            obj.change_sources(src, name, add=["DocumentObject.Заказ"])
    assert _snapshot(tmp_path) == before

    import shutil
    shutil.rmtree(kind_dir)
    _link_dir(kind_dir, outside)
    before = _snapshot(outside)
    with pytest.raises(OpPreconditionError, match="за пределы дерева"):
        obj.change_sources(src, "П", add=["DocumentObject.Заказ"])
    assert _snapshot(outside) == before
