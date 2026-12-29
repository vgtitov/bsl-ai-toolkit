"""`child add` не тащит у образца то, что делает новый элемент чужим.

Найдено на реальных задачах (клон реквизита после движка правили скриптами):
- синоним образца на нескольких языках → у нового элемента ТОТ ЖЕ текст во всех языках (en с русским текстом);
- индекс, проверка заполнения, связи параметров выбора, значение заполнения образца → у нового элемента
  (в одном расширении вышло 34 индекса вместо 5);
- первый элемент в пустой `<ChildObjects/>` (новый регистр) не добавлялся вовсе;
- значение в ЗАИМСТВОВАННОЕ перечисление: загрузка и проверка конфигурации зелёные, в рантайме значения нет.
"""
from pathlib import Path

import pytest

from onec_metadata.ops import OpPreconditionError
from onec_metadata.ops.add_child import add_child

FIX = Path(__file__).resolve().parent / "fixtures"

CFG_HEAD = ('\ufeff<?xml version="1.0" encoding="UTF-8"?>\r\n<MetaDataObject xmlns="http://v8.1c.ru/8.3/MDClasses" '
            'xmlns:cfg="http://v8.1c.ru/8.1/data/enterprise/current-config" xmlns:v8="http://v8.1c.ru/8.1/data/core" '
            'xmlns:xr="http://v8.1c.ru/8.3/xcf/readable" xmlns:xs="http://www.w3.org/2001/XMLSchema" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" version="2.20">\r\n')

CFG_CATALOG = CFG_HEAD + """\t<Catalog uuid="c0000000-0000-0000-0000-000000000001">
\t\t<Properties>
\t\t\t<Name>Товары</Name>
\t\t</Properties>
\t\t<ChildObjects>
\t\t\t<Attribute uuid="a0000000-0000-0000-0000-000000000001">
\t\t\t\t<Properties>
\t\t\t\t\t<Name>Артикул</Name>
\t\t\t\t\t<Synonym>
\t\t\t\t\t\t<v8:item>
\t\t\t\t\t\t\t<v8:lang>ru</v8:lang>
\t\t\t\t\t\t\t<v8:content>Артикул</v8:content>
\t\t\t\t\t\t</v8:item>
\t\t\t\t\t\t<v8:item>
\t\t\t\t\t\t\t<v8:lang>en</v8:lang>
\t\t\t\t\t\t\t<v8:content>SKU</v8:content>
\t\t\t\t\t\t</v8:item>
\t\t\t\t\t</Synonym>
\t\t\t\t\t<Comment>заметка образца</Comment>
\t\t\t\t\t<Type>
\t\t\t\t\t\t<v8:Type>xs:boolean</v8:Type>
\t\t\t\t\t</Type>
\t\t\t\t\t<FillValue xsi:type="xs:boolean">true</FillValue>
\t\t\t\t\t<FillChecking>ShowError</FillChecking>
\t\t\t\t\t<ChoiceParameterLinks>
\t\t\t\t\t\t<xr:Link>
\t\t\t\t\t\t\t<xr:Name>Отбор.Владелец</xr:Name>
\t\t\t\t\t\t\t<xr:DataPath xsi:type="xs:string">Catalog.Товары.Attribute.Владелец</xr:DataPath>
\t\t\t\t\t\t</xr:Link>
\t\t\t\t\t</ChoiceParameterLinks>
\t\t\t\t\t<Indexing>Index</Indexing>
\t\t\t\t\t<FullTextSearch>DontUse</FullTextSearch>
\t\t\t\t</Properties>
\t\t\t</Attribute>
\t\t</ChildObjects>
\t</Catalog>
</MetaDataObject>""".replace("\n", "\r\n")

EDT_CATALOG = """<?xml version="1.0" encoding="UTF-8"?>
<mdclass:Catalog xmlns:core="http://g5.1c.ru/v8/dt/mcore" xmlns:mdclass="http://g5.1c.ru/v8/dt/metadata/mdclass" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" uuid="c0000000-0000-0000-0000-000000000001">
  <name>Товары</name>
  <attributes uuid="a0000000-0000-0000-0000-000000000001">
    <name>Артикул</name>
    <synonym>
      <key>ru</key>
      <value>Артикул</value>
    </synonym>
    <synonym>
      <key>en</key>
      <value>SKU</value>
    </synonym>
    <comment>заметка образца</comment>
    <type>
      <types>Boolean</types>
    </type>
    <fillValue xsi:type="core:BooleanValue">
      <value>true</value>
    </fillValue>
    <fillChecking>ShowError</fillChecking>
    <indexing>Index</indexing>
    <fullTextSearch>DontUse</fullTextSearch>
  </attributes>
</mdclass:Catalog>
"""


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_bytes(text.encode("utf-8"))
    return p


def _last_attr_cfg(text):
    return text[text.rindex("<Attribute "):]


def test_cfg_clone_takes_only_given_languages_and_ide_defaults(tmp_path):
    p = _write(tmp_path, "Товары.xml", CFG_CATALOG)
    add_child(p, "Attribute", "Код1С", "Код в 1С", "xs:string")
    new = _last_attr_cfg(p.read_bytes().decode("utf-8"))
    assert new.count("<v8:item>") == 1 and "<v8:lang>ru</v8:lang>" in new and "SKU" not in new
    for line in ("<Comment/>", '<FillValue xsi:nil="true"/>', "<FillChecking>DontCheck</FillChecking>",
                 "<ChoiceParameterLinks/>", "<Indexing>DontIndex</Indexing>", "<FullTextSearch>Use</FullTextSearch>"):
        assert line in new, line
    old = p.read_bytes().decode("utf-8")[:p.read_bytes().decode("utf-8").rindex("<Attribute ")]
    assert "<Indexing>Index</Indexing>" in old and "SKU" in old         # образец не тронут
    assert p.read_bytes().count(b"\n") == p.read_bytes().count(b"\r\n")


def test_cfg_clone_several_languages(tmp_path):
    p = _write(tmp_path, "Товары.xml", CFG_CATALOG)
    add_child(p, "Attribute", "Код1С", {"ru": "Код", "en": "Code", "kk": "Код"}, "xs:string")
    new = _last_attr_cfg(p.read_bytes().decode("utf-8"))
    assert new.count("<v8:item>") == 3
    assert new.index("<v8:lang>ru<") < new.index("<v8:lang>en<") < new.index("<v8:lang>kk<")
    assert "<v8:content>Code</v8:content>" in new
    assert "\t\t\t\t\t\t</v8:item>\r\n\t\t\t\t\t</Synonym>" in new        # отступ закрытия как у IDE


def test_edt_clone_takes_only_given_languages_and_ide_defaults(tmp_path):
    p = _write(tmp_path, "Товары.mdo", EDT_CATALOG)
    add_child(p, "Attribute", "Код1С", "Код в 1С", "String")
    text = p.read_bytes().decode("utf-8")
    new = text[text.rindex("<attributes "):]
    assert new.count("<synonym>") == 1 and "SKU" not in new
    for tag in ("<comment>", "<fillChecking>", "<indexing>"):
        assert tag not in new, tag
    assert "<fullTextSearch>Use</fullTextSearch>" in new
    assert '<fillValue xsi:type="core:UndefinedValue"/>' in new
    assert "    </synonym>\n    <type>" in new


def test_cfg_first_child_into_empty_child_objects(tmp_path):
    reg = _write(tmp_path, "Регистр.xml", CFG_HEAD.replace("\r\n", "\n") + """\t<InformationRegister uuid="r0000000-0000-0000-0000-000000000001">
\t\t<Properties>
\t\t\t<Name>Регистр</Name>
\t\t</Properties>
\t\t<ChildObjects/>
\t</InformationRegister>
</MetaDataObject>""")
    add_child(reg, "Dimension", "Склад", "Склад", "xs:string", donor=FIX / "register.xml")
    text = reg.read_bytes().decode("utf-8")
    assert "\t\t<ChildObjects>\n\t\t\t<Dimension uuid=" in text
    assert "\t\t\t</Dimension>\n\t\t</ChildObjects>\n\t</InformationRegister>" in text
    assert "<Name>Склад</Name>" in text
    add_child(reg, "Dimension", "Номенклатура", "Номенклатура", "xs:string")    # дальше — обычный клон
    assert text.count("<Dimension ") == 1 and reg.read_bytes().decode("utf-8").count("<Dimension ") == 2


@pytest.mark.parametrize("eol", ["\r\n", "\n"])
def test_first_child_keeps_file_line_endings(tmp_path, eol):
    """Донор с CRLF, целевой файл — с CRLF или LF: в результате один стиль перевода строки."""
    text = (CFG_HEAD.replace("\r\n", "\n") + "\t<InformationRegister uuid=\"r0000000-0000-0000-0000-00000000000a\">\n"
            "\t\t<Properties>\n\t\t\t<Name>Регистр</Name>\n\t\t</Properties>\n\t\t<ChildObjects/>\n"
            "\t</InformationRegister>\n</MetaDataObject>").replace("\n", eol)
    reg = _write(tmp_path, "Регистр.xml", text)
    add_child(reg, "Dimension", "Склад", "Склад", "xs:string", donor=FIX / "register.xml")
    b = reg.read_bytes()
    assert b"\r\n" in (FIX / "register.xml").read_bytes()
    if eol == "\r\n":
        assert b.count(b"\n") == b.count(b"\r\n")
    else:
        assert b"\r" not in b


@pytest.mark.parametrize("fmt", ["cfg", "edt"])
def test_value_into_adopted_enum_refused(tmp_path, fmt):
    if fmt == "cfg":
        text = CFG_HEAD + ("\t<Enum uuid=\"e0000000-0000-0000-0000-000000000001\">\r\n\t\t<Properties>\r\n"
                           "\t\t\t<Name>Статусы</Name>\r\n\t\t\t<ObjectBelonging>Adopted</ObjectBelonging>\r\n"
                           "\t\t</Properties>\r\n\t\t<ChildObjects/>\r\n\t</Enum>\r\n</MetaDataObject>")
        p = _write(tmp_path, "Статусы.xml", text)
    else:
        p = _write(tmp_path, "Статусы.mdo", '<?xml version="1.0" encoding="UTF-8"?>\n<mdclass:Enum '
                   'xmlns:mdclass="http://g5.1c.ru/v8/dt/metadata/mdclass" uuid="e0000000-0000-0000-0000-000000000001">\n'
                   "  <name>Статусы</name>\n  <objectBelonging>Adopted</objectBelonging>\n</mdclass:Enum>\n")
    before = p.read_bytes()
    with pytest.raises(OpPreconditionError, match="ЗАИМСТВОВАННОЕ перечисление"):
        add_child(p, "EnumValue", "Принята", "Принята")
    assert p.read_bytes() == before
