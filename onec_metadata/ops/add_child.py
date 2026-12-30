"""Generic-добавление дочернего элемента объекту метаданных.

Виды: Attribute, Dimension, Resource, AddressingAttribute (типизированные),
EnumValue, TabularSection, Command (без типа) — в обоих форматах (Конфигуратор
`*.xml` и EDT `*.mdo`).

Опциональный `parent` — имя табличной части: элемент добавляется ВНУТРЬ неё
(например реквизит табличной части), иначе — в корень объекта.

Паттерн: deepcopy последнего элемента того же вида В ТОЙ ЖЕ ОБЛАСТИ (наследует
отступы/структуру, как сгенерировала бы IDE), замена uuid/имени/синонима/типа.
Поиск и вставка — по ПРЯМЫМ детям области (а не потомкам), чтобы корневые и
вложенные (в ТЧ) элементы не путались.
"""
import copy
import uuid as uuidlib
from pathlib import Path

from lxml import etree

from onec_metadata.formats import configurator as cfg
from onec_metadata.ops import OpPreconditionError
from onec_metadata.validate import validate_name, validate_type_ref


def _regen_uuids(element) -> None:
    """Присвоить свежий uuid КАЖДОМУ элементу поддерева с атрибутом uuid.

    deepcopy копирует ВСЕ вложенные идентификаторы; без регенерации новый
    элемент дублирует uuid'ы образца (напр. вложенные реквизиты табличной части)
    → коллизия в конфигурации.
    """
    for el in element.xpath("descendant-or-self::*[@uuid]"):
        el.set("uuid", str(uuidlib.uuid4()))


def _clear_cfg_semantics(new, tag: str) -> None:
    """Очистить у КЛОНА семантически-определяющие поля образца, чтобы не тащить
    чужие ссылки/обработчики (scope-граница: без анализа/инжекта ссылок).

    - Column: `References` (ссылки на реквизиты чужих документов) → пусто;
    - URLTemplate: `Handler` вложенных методов → пусто;
    - Operation: `ProcedureName` → пусто.
    Пользователь заполняет их осознанно после создания стаба.
    """
    if tag == "Column":
        for refs in new.xpath("md:Properties/md:References", namespaces=cfg.NS):
            cfg.remove_children(refs, refs.xpath("xr:Item", namespaces=cfg.NS))
    elif tag == "URLTemplate":
        for h in new.xpath(".//md:Handler", namespaces=cfg.NS):
            h.text = None
    elif tag == "Operation":
        for pn in new.xpath("md:Properties/md:ProcedureName", namespaces=cfg.NS):
            pn.text = None


def _reidentify_cfg(new, old_name: str, new_name: str) -> None:
    """Сделать идентификаторы нового поддерева уникальными (Конфигуратор).

    Помимо uuid: у элементов, ПОРОЖДАЮЩИХ тип (табличная часть), в InternalInfo
    есть GeneratedType с TypeId/ValueId и именем вида `Тип.Объект.Имя`. Их тоже
    регенерируем, а имя порождаемого типа перенацеливаем на новое имя элемента.
    """
    _regen_uuids(new)
    for tag in ("TypeId", "ValueId"):
        for el in new.xpath(f".//xr:{tag}", namespaces=cfg.NS):
            el.text = str(uuidlib.uuid4())
    for gt in new.xpath(".//xr:GeneratedType", namespaces=cfg.NS):
        nm = gt.get("name")
        if nm and old_name and nm.endswith("." + old_name):
            gt.set("name", nm[: -len(old_name)] + new_name)

# Поведение типизированного элемента, которое клон НЕ должен брать у образца (иначе новый реквизит молча
# получает чужой индекс, проверку заполнения, связи параметров выбора с реквизитами образца): значения, как
# у нового элемента в IDE. Конфигуратор — (тег, значение; None = пусто), EDT — тег убирается (IDE не пишет
# умолчание), кроме fullTextSearch (EDT пишет Use) и fillValue (UndefinedValue).
_CFG_RESET = (("Indexing", "DontIndex"), ("FillChecking", "DontCheck"), ("FullTextSearch", "Use"),
              ("Comment", None), ("ToolTip", None), ("Format", None), ("EditFormat", None),
              ("ChoiceParameterLinks", None), ("ChoiceParameters", None), ("LinkByType", None))
_EDT_DROP = ("indexing", "fillChecking", "comment", "toolTip", "format", "editFormat",
             "choiceParameterLinks", "choiceParameters", "linkByType")


def _reset_cfg_behaviour(props) -> None:
    for tag, value in _CFG_RESET:
        for el in props.xpath(f"md:{tag}", namespaces=cfg.NS):
            for kid in list(el):
                el.remove(kid)
            el.text = value
    for fv in props.xpath("md:FillValue", namespaces=cfg.NS):
        for kid in list(fv):
            fv.remove(kid)
        fv.attrib.clear()
        fv.text = None
        fv.set(cfg.q("xsi", "nil"), "true")


def _reset_edt_behaviour(new) -> None:
    cfg.remove_children(new, new.xpath(" | ".join(_EDT_DROP)))
    for el in new.xpath("fullTextSearch"):
        el.text = "Use"
    for fv in new.xpath("fillValue"):
        for kid in list(fv):
            fv.remove(kid)
        fv.attrib.clear()
        fv.text = None
        fv.set(cfg.q("xsi", "type"), "core:UndefinedValue")


def _normalize_synonym(synonym) -> dict:
    if isinstance(synonym, dict):
        return dict(synonym)
    return {None: synonym}                  # один текст — на основной язык образца


def _set_synonym_cfg(props, synonym) -> None:
    """Синоним клона: ровно заданные языки (а не текст во всех языках образца — en с русским текстом)."""
    syns = props.xpath("md:Synonym", namespaces=cfg.NS)
    if not syns:
        return
    syn = syns[0]
    wanted = _normalize_synonym(synonym)
    items = syn.xpath("v8:item", namespaces=cfg.NS)
    if not items:
        if not any(wanted.values()):
            return
        lvl, nl = _indent_of(syn), _nl_of(syn)
        syn.text = nl + lvl + "\t"
        item = etree.SubElement(syn, cfg.q("v8", "item"))
        item.text = nl + lvl + "\t\t"
        lang = etree.SubElement(item, cfg.q("v8", "lang"))
        lang.text, lang.tail = "ru", nl + lvl + "\t\t"
        content = etree.SubElement(item, cfg.q("v8", "content"))
        content.tail = nl + lvl + "\t"
        item.tail = nl + lvl
        items = [item]
    langs = [i.xpath("string(v8:lang)", namespaces=cfg.NS) for i in items]
    if None in wanted:
        wanted = {("ru" if "ru" in langs else langs[0]): wanted[None]}
    template, prev, keep = items[0], None, []
    for lang, text in wanted.items():
        el = template if prev is None else copy.deepcopy(template)
        if prev is not None:
            cfg.place_after(prev, el)
        el.xpath("v8:lang", namespaces=cfg.NS)[0].text = lang
        el.xpath("v8:content", namespaces=cfg.NS)[0].text = text
        keep.append(el)
        prev = el
    cfg.remove_children(syn, [i for i in syn.xpath("v8:item", namespaces=cfg.NS) if i not in keep])


def _set_synonym_edt(new, synonym) -> None:
    wanted = _normalize_synonym(synonym)
    items = new.xpath("synonym")
    if not items:
        if not any(wanted.values()):
            return
        name = new.xpath("name")[0]
        lvl, nl = _indent_of(name), _nl_of(name)
        el = etree.Element("synonym")
        el.text = nl + lvl + "  "
        key = etree.SubElement(el, "key")
        key.text, key.tail = "ru", nl + lvl + "  "
        val = etree.SubElement(el, "value")
        val.tail = nl + lvl
        cfg.place_after(name, el)
        items = [el]
    langs = [i.xpath("string(key)") for i in items]
    if None in wanted:
        wanted = {("ru" if "ru" in langs else langs[0]): wanted[None]}
    template, prev, keep = items[0], None, []
    for lang, text in wanted.items():
        el = template if prev is None else copy.deepcopy(template)
        if prev is not None:
            cfg.place_after(prev, el)
        el.xpath("key")[0].text = lang
        el.xpath("value")[0].text = text
        keep.append(el)
        prev = el
    cfg.remove_children(new, [i for i in new.xpath("synonym") if i not in keep])


def _refuse_adopted_enum(path: Path, kind: str) -> None:
    if kind != "EnumValue":
        return
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    if "<objectBelonging>Adopted" in text or "<ObjectBelonging>Adopted" in text:
        raise OpPreconditionError(
            "значение в ЗАИМСТВОВАННОЕ перечисление расширением не добавляется: загрузка и проверка "
            "конфигурации проходят, но в рантайме значения нет (платформа 8.3.27, режим совместимости "
            "8.3.21). Новое значение — правкой основной конфигурации")


def _indent_of(el) -> str:
    """Отступ строки, с которой начинается элемент: хвост предыдущего соседа или текст родителя."""
    prev = el.getprevious()
    ws = prev.tail if prev is not None else el.getparent().text
    return (ws or "\n").split("\n")[-1]


def _nl_of(el) -> str:
    """Перевод строки файла: CRLF выгрузки Конфигуратора живёт в пробельных узлах дерева как `\r\n`."""
    prev = el.getprevious()
    ws = (prev.tail if prev is not None else el.getparent().text) or ""
    return "\r\n" if "\r" in ws else "\n"


def _match_eol(new, nl: str) -> None:
    """Образец из донора с другим переводом строки (CRLF ↔ LF) — к стилю целевого файла."""
    for el in new.iter():
        for attr in ("text", "tail"):
            v = getattr(el, attr)
            if v and not v.strip():
                setattr(el, attr, v.replace("\r\n", "\n") if nl == "\n" else
                        v.replace("\r\n", "\n").replace("\n", "\r\n"))


def _append_first(scope, new) -> None:
    """Первый элемент в пустой `<ChildObjects/>`: отступы — как у IDE, по отступу самого контейнера."""
    lvl, nl = _indent_of(scope), _nl_of(scope)
    scope.text = nl + lvl + "\t"
    scope.append(new)
    new.tail = nl + lvl


# вид → (тег Конфигуратора (ns md), тег EDT, типизирован?)
KINDS = {
    "Attribute": ("Attribute", "attributes", True),
    "Dimension": ("Dimension", "dimensions", True),
    "Resource": ("Resource", "resources", True),
    "EnumValue": ("EnumValue", "enumValues", False),
    "TabularSection": ("TabularSection", "tabularSections", False),
    "Command": ("Command", "commands", False),
    # реквизит адресации Задачи (Task) — типизированный, как обычный реквизит
    "AddressingAttribute": ("AddressingAttribute", "addressingAttributes", True),
    # без типа: графа журнала документов, шаблон URL HTTP-сервиса, операция веб-сервиса.
    # Оба формата проверены на реале: Конфигуратор — выгрузка УТ; EDT-теги
    # (columns/urlTemplates/operations) — EDT-выгрузка ERP 2.5, 2026-07-14.
    # NB: метод HTTP-сервиса (дитя urlTemplates) в EDT = <methods> — как вид пока не поддержан.
    "Column": ("Column", "columns", False),
    "URLTemplate": ("URLTemplate", "urlTemplates", False),
    "Operation": ("Operation", "operations", False),
}


def add_child(object_path: Path, kind: str, name: str, synonym: "str | dict[str, str]",
              type_ref: str | None = None, parent: str | None = None,
              donor: Path | None = None) -> None:
    """Добавить дочерний элемент. Если в объекте нет элемента-образца нужного
    вида, образец берётся из объекта-ДОНОРА `donor` (однотипного объекта той же
    конфигурации) — так создание «с нуля» остаётся версия-корректным.

    `synonym` — текст (на основной язык образца: ru, если он есть) или {язык: текст};
    других языков образца у нового элемента не будет."""
    if kind not in KINDS:
        raise OpPreconditionError(
            f"Неизвестный вид '{kind}'. Поддержаны: {', '.join(sorted(KINDS))}")
    validate_name(name)
    cfg_tag, edt_tag, typed = KINDS[kind]
    if typed and not type_ref:
        raise OpPreconditionError(f"Для вида '{kind}' обязателен type_ref")
    if type_ref:
        validate_type_ref(type_ref)
    tref = type_ref if typed else None

    is_mdo = str(object_path).endswith(".mdo")
    if kind == "EnumValue" and parent is None and _is_adopted(object_path):
        # Загрузка, CheckConfig и UpdateDBCfg расширения проходят, а в сеансе значения нет:
        # `Перечисления.X.Новое` — «Поле объекта не обнаружено» (8.3.27, совместимость 8.3.21).
        raise OpPreconditionError(
            f"Значение '{name}' в ЗАИМСТВОВАННОЕ перечисление расширение не добавит: загрузка и "
            "CheckConfig пройдут, но в сеансе значения не будет. Новое значение — правкой "
            "основной конфигурации")
    if donor is not None:
        if str(donor).endswith(".mdo") != is_mdo:
            raise OpPreconditionError("Формат донора должен совпадать с целевым")
        if parent is not None:
            raise OpPreconditionError(
                "Донор поддержан только на корневом уровне (без --parent)")

    _refuse_adopted_enum(object_path, kind)
    if is_mdo:
        _add_edt(object_path, edt_tag, name, synonym, tref, parent, donor)
    else:
        _add_configurator(object_path, cfg_tag, name, synonym, tref, parent, donor)


def _is_adopted(path: Path) -> bool:
    text = path.read_text(encoding="utf-8-sig")
    return "<objectBelonging>Adopted" in text or "<ObjectBelonging>Adopted" in text


def _cfg_donor_sample(donor_path: Path, tag: str):
    # ТОЛЬКО корневой уровень (не внутри ТЧ) — иначе внутренние отступы образца
    # окажутся глубже целевого корневого уровня.
    ddoc = cfg.load(donor_path)
    hits = ddoc.xpath(
        f"//md:ChildObjects[not(ancestor::md:TabularSection)]/md:{tag}",
        namespaces=cfg.NS)
    if not hits:
        raise OpPreconditionError(
            f"В доноре нет корневого элемента-образца {tag}")
    sample = hits[-1]
    if sample.xpath(".//xr:GeneratedType", namespaces=cfg.NS):
        raise OpPreconditionError(
            "Донор для элементов с порождаемым типом (ТЧ) не поддержан — сделайте в IDE")
    return sample


def _edt_donor_sample(donor_path: Path, tag: str):
    ddoc = cfg.load(donor_path)
    hits = ddoc.getroot().xpath(tag)  # прямые дети корня — корневой уровень
    if not hits:
        raise OpPreconditionError(
            f"В доноре нет корневого элемента-образца {tag}")
    return hits[-1]


# ---------- Конфигуратор (*.xml) ----------

def _cfg_scope(doc, parent: str | None):
    """Элемент ChildObjects: корневой объекта или указанной табличной части."""
    if parent is None:
        roots = doc.xpath(
            "//md:ChildObjects[not(ancestor::md:TabularSection)]",
            namespaces=cfg.NS)
        if not roots:
            raise OpPreconditionError("У объекта нет корневого ChildObjects")
        return roots[0]
    ts = doc.xpath(
        f"//md:TabularSection[md:Properties/md:Name='{parent}']/md:ChildObjects",
        namespaces=cfg.NS)
    if not ts:
        raise OpPreconditionError(f"Табличная часть '{parent}' не найдена")
    return ts[0]


def _add_configurator(path: Path, tag: str, name: str, synonym: str,
                      type_ref: str | None, parent: str | None,
                      donor: Path | None = None) -> None:
    doc = cfg.load(path)
    scope = _cfg_scope(doc, parent)

    names = scope.xpath(f"md:{tag}/md:Properties/md:Name/text()",
                        namespaces=cfg.NS)
    if name in names:
        raise OpPreconditionError(f"{tag} '{name}' уже существует")

    samples = scope.xpath(f"md:{tag}", namespaces=cfg.NS)
    if samples:
        sample, anchor = samples[-1], samples[-1]
    elif donor is not None:
        sample = _cfg_donor_sample(donor, tag)  # образец из другого объекта
        kids = scope.xpath("*")
        anchor = kids[-1] if kids else None     # пустой ChildObjects — первый элемент
    else:
        raise OpPreconditionError(
            f"В области нет элемента-образца {tag} (задайте donor для создания с нуля)")

    new = copy.deepcopy(sample)
    old_name = (new.xpath("md:Properties/md:Name/text()",
                          namespaces=cfg.NS) or [""])[0]
    _reidentify_cfg(new, old_name, name)
    props = new.xpath("md:Properties", namespaces=cfg.NS)[0]
    props.xpath("md:Name", namespaces=cfg.NS)[0].text = name
    _set_synonym_cfg(props, synonym)
    _clear_cfg_semantics(new, tag)
    if KINDS_TYPED_CFG.get(tag):
        _reset_cfg_behaviour(props)

    if type_ref is not None:
        type_els = props.xpath("md:Type", namespaces=cfg.NS)
        if not type_els:
            raise OpPreconditionError(f"У образца {tag} нет Type")
        v8types = type_els[0].xpath(".//v8:Type", namespaces=cfg.NS)
        if not v8types:
            raise OpPreconditionError(f"У образца {tag} нет v8:Type")
        v8types[0].text = type_ref
        to_remove = list(v8types[1:]) + type_els[0].xpath(
            "v8:StringQualifiers | v8:NumberQualifiers | v8:DateQualifiers",
            namespaces=cfg.NS)
        cfg.remove_children(type_els[0], to_remove)

    if anchor is None:
        _append_first(scope, new)
    else:
        cfg.place_after(anchor, new)
    if donor is not None:
        _match_eol(new, _nl_of(new))
    cfg.save(doc, path)


# ---------- EDT (*.mdo) ----------

def _edt_scope(doc, parent: str | None):
    """Элемент-контейнер: корневой объект (mdclass:*) или табличная часть."""
    if parent is None:
        return doc.getroot()
    ts = doc.xpath(f"//tabularSections[name='{parent}']")
    if not ts:
        raise OpPreconditionError(f"Табличная часть '{parent}' не найдена")
    return ts[0]


def _add_edt(path: Path, tag: str, name: str, synonym: str,
             type_ref: str | None, parent: str | None,
             donor: Path | None = None) -> None:
    doc = cfg.load(path)
    scope = _edt_scope(doc, parent)

    names = scope.xpath(f"{tag}/name/text()")
    if name in names:
        raise OpPreconditionError(f"{tag} '{name}' уже существует")

    samples = scope.xpath(tag)
    if samples:
        sample, anchor = samples[-1], samples[-1]
    elif donor is not None:
        sample = _edt_donor_sample(donor, tag)
        kids = scope.xpath("*")
        if not kids:
            raise OpPreconditionError(
                "Пустой контейнер — добавление первого элемента отдельная операция")
        anchor = kids[-1]       # в EDT у объекта всегда есть name — пустым корень не бывает
    else:
        raise OpPreconditionError(
            f"В области нет элемента-образца {tag} (задайте donor для создания с нуля)")

    new = copy.deepcopy(sample)
    _regen_uuids(new)  # свежие uuid всему поддереву (вложенные элементы тоже)
    new.xpath("name")[0].text = name
    _set_synonym_edt(new, synonym)
    if KINDS_TYPED_EDT.get(tag):
        _reset_edt_behaviour(new)

    if type_ref is not None:
        type_els = new.xpath("type")
        if not type_els or not type_els[0].xpath("types"):
            raise OpPreconditionError(f"У образца {tag} нет type/types")
        types = type_els[0].xpath("types")
        types[0].text = type_ref
        to_remove = list(types[1:]) + type_els[0].xpath(
            "stringQualifiers | numberQualifiers | dateQualifiers")
        cfg.remove_children(type_els[0], to_remove)

    cfg.place_after(anchor, new)
    if donor is not None:
        _match_eol(new, _nl_of(new))
    cfg.save(doc, path)


KINDS_TYPED_CFG = {c: t for c, _, t in KINDS.values()}
KINDS_TYPED_EDT = {e: t for _, e, t in KINDS.values()}
