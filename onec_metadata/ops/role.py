"""Права роли: выдать/установить право объекта в файле прав роли.

Права роли Конфигуратора лежат отдельным файлом `Roles/<Роль>/Ext/Rights.xml`
(namespace `http://v8.1c.ru/8.2/roles`): заголовочные флаги + список
`<object><name>Тип.Имя</name><right><name>Право</name><value>true|false</value>…`.

`grant_right`:
- объект уже есть, право есть → устанавливаем значение (идемпотентно);
- объект есть, права нет → добавляем право (deepcopy последнего права объекта);
- объекта нет → создаём запись объекта (deepcopy последнего `<object>`, одно право).
Пустой файл прав (новая роль: только три флага) — первый объект пишется по формату
корпуса: `<object>` с отступом табами после флагов. Права EDT (`Roles/<Роль>/Rights.rights`) — ТОТ ЖЕ формат/namespace
(корень дополнительно несёт xsi:type="Rights", отступы табами) — работает этот же
код; проверено на структуре реальной EDT-выгрузки ERP 2.5 (test_role_edt).
"""
import copy
from pathlib import Path

from lxml import etree

from onec_metadata.formats import configurator as cfg
from onec_metadata.ops import OpPreconditionError
from onec_metadata.validate import validate_name, validate_ref_path

NS = cfg.NS


def grant_right(rights_path: Path, object_ref: str, right_name: str,
                value: bool = True) -> None:
    validate_ref_path(object_ref)  # права могут ссылаться и на ТЧ/реквизит
    validate_name(right_name)
    val_text = "true" if value else "false"

    doc = cfg.load(rights_path)
    root = doc.getroot()

    target = _find_object(root, object_ref)
    if target is not None:
        _grant_in_object(target, right_name, val_text)
    else:
        _create_object(root, object_ref, right_name, val_text)
    cfg.save(doc, rights_path)


def _find_object(root, object_ref):
    for obj in root.xpath("roles:object", namespaces=NS):
        nm = obj.xpath("roles:name/text()", namespaces=NS)
        if nm and nm[0] == object_ref:
            return obj
    return None


def _grant_in_object(obj, right_name: str, val_text: str) -> None:
    rights = obj.xpath("roles:right", namespaces=NS)
    for rt in rights:
        rn = rt.xpath("roles:name/text()", namespaces=NS)
        if rn and rn[0] == right_name:  # право есть → установить значение
            rt.xpath("roles:value", namespaces=NS)[0].text = val_text
            return
    if not rights:
        raise OpPreconditionError(
            f"У объекта нет права-образца (создание с нуля — отдельная операция)")
    new = copy.deepcopy(rights[-1])
    new.xpath("roles:name", namespaces=NS)[0].text = right_name
    new.xpath("roles:value", namespaces=NS)[0].text = val_text
    cfg.place_after(rights[-1], new)


def _create_object(root, object_ref: str, right_name: str, val_text: str) -> None:
    samples = root.xpath("roles:object", namespaces=NS)
    if not samples:
        _first_object(root, object_ref, right_name, val_text)
        return
    sample = samples[-1]
    new = copy.deepcopy(sample)
    new.xpath("roles:name", namespaces=NS)[0].text = object_ref
    rights = new.xpath("roles:right", namespaces=NS)
    # оставить одно право (последнее — сохраняет закрывающий отступ), задать имя/значение
    rights[-1].xpath("roles:name", namespaces=NS)[0].text = right_name
    rights[-1].xpath("roles:value", namespaces=NS)[0].text = val_text
    for extra in rights[:-1]:
        extra.getparent().remove(extra)
    cfg.place_after(sample, new)


def _first_object(root, object_ref: str, right_name: str, val_text: str) -> None:
    """Первый `<object>` в файле прав новой роли — после флагов, отступы табами, как в выгрузках."""
    kids = list(root)
    if not kids:
        raise OpPreconditionError("файл прав без флагов setForNewObjects… — не похож на права роли")
    last = kids[-1]
    ws = last.tail or "\n"
    nl = "\r\n" if "\r" in ws else "\n"
    q = "{%s}" % NS["roles"]
    obj = etree.SubElement(root, q + "object")
    obj.text = nl + "\t\t"
    name = etree.SubElement(obj, q + "name")
    name.text, name.tail = object_ref, nl + "\t\t"
    right = etree.SubElement(obj, q + "right")
    right.text = nl + "\t\t\t"
    rn = etree.SubElement(right, q + "name")
    rn.text, rn.tail = right_name, nl + "\t\t\t"
    rv = etree.SubElement(right, q + "value")
    rv.text, rv.tail = val_text, nl + "\t\t"
    right.tail = nl + "\t"
    obj.tail = ws
    last.tail = nl + "\t"
