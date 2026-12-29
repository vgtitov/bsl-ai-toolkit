"""1c-meta: HTTP-сервис (шаблоны URL, методы), роль (права с нуля), общая форма.

Каркас — эталоны EDT 2025.2.6.4 (`fixtures/objects/ide`). Шаблон и метод — формат корпуса типовой ERP 2.5
(EDT: `httpMethod` для GET не пишется) и выгрузки Конфигуратора 8.3.27 (загрузка и обратная выгрузка
совпали байт в байт).
"""
import re
import shutil
from pathlib import Path

import pytest

from onec_metadata.ops import OpPreconditionError
from onec_metadata.ops import http_service as hs
from onec_metadata.ops import object as obj
from onec_metadata.ops.role import grant_right

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "objects"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MARK = "МаркерЭталона"


def norm(text: str) -> str:
    seen = {}
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    return UUID.sub(lambda m: "U%d" % seen.setdefault(m.group(), len(seen) + 1), text)


def read(p: Path) -> str:
    return p.read_bytes().decode("utf-8")


def project(tmp_path: Path, fmt: str) -> Path:
    dst = tmp_path / fmt
    shutil.copytree(FIX / "skeleton" / f"{fmt}_base", dst)
    return dst


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
@pytest.mark.parametrize("kind", ["HTTPService", "Role", "CommonForm"])
def test_template_matches_ide(fmt, kind):
    text = obj.render(obj._template(fmt, "own", kind), fmt, MARK, {"ru": "Маркер синоним"})
    ide = FIX / "ide" / fmt / f"{kind}.{'mdo' if fmt == 'edt' else 'xml'}"
    assert norm(text) == norm(read(ide))
    for rel, tpl in obj.META["kinds"][kind].get("files", {}).get(fmt, {}).items():
        # выгрузка EDT в XML кончает права переводом строки, Конфигуратор — нет (эталон — как у Конфигуратора)
        assert (norm((obj.TPL / fmt / "own" / tpl).read_text(encoding="utf-8")).rstrip("\n")
                == norm(read(FIX / "ide" / fmt / tpl)).rstrip("\n"))


# ---------- HTTP-сервис ----------

def _service(tmp_path, fmt, **kw):
    src = project(tmp_path, fmt)
    path = obj.add(src, "HTTPService", "Склад", {"ru": "Склад"}, http=hs.HttpService("wms", **kw))
    return src, path


def test_service_edt_as_in_corpus(tmp_path):
    src, path = _service(tmp_path, "edt", reuse_sessions="Use", session_max_age=60)
    text = read(path)
    assert ("  </synonym>\n  <rootURL>wms</rootURL>\n  <reuseSessions>Use</reuseSessions>\n"
            "  <sessionMaxAge>60</sessionMaxAge>\n</mdclass:HTTPService>") in text
    hs.add_template(src, "edt", "Склад", "Остатки", "/stocks/{Склад}", {"ru": "Остатки"})
    hs.add_method(src, "edt", "Склад", "Остатки", "GET")
    hs.add_method(src, "edt", "Склад", "Остатки", "Записать", "post", handler="ОстаткиЗаписать")
    hs.add_template(src, "edt", "Склад", "Пинг", "/ping")
    text = read(path)
    assert ("    <template>/stocks/{Склад}</template>\n"
            "    <methods uuid=") in text
    assert "      <name>GET</name>\n      <handler>ОстаткиGET</handler>\n    </methods>\n" in text
    assert ("      <name>Записать</name>\n      <httpMethod>POST</httpMethod>\n"
            "      <handler>ОстаткиЗаписать</handler>\n    </methods>\n  </urlTemplates>\n"
            "  <urlTemplates uuid=") in text
    assert text.endswith("    <template>/ping</template>\n  </urlTemplates>\n</mdclass:HTTPService>\n")
    manifest = read(src / "Configuration" / "Configuration.mdo")
    assert "<httpServices>HTTPService.Склад</httpServices>" in manifest


def test_service_cfg_as_in_dump(tmp_path):
    src, path = _service(tmp_path, "cfg")
    raw = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")       # как после выгрузки
    path.write_bytes(raw)
    assert "<RootURL>wms</RootURL>\r\n\t\t\t<ReuseSessions>AutoUse</ReuseSessions>" in read(path)
    hs.add_template(src, "cfg", "Склад", "Остатки", "/stocks", {"ru": "Остатки"})
    hs.add_template(src, "cfg", "Склад", "Пинг", "/ping")
    hs.add_method(src, "cfg", "Склад", "Пинг", "Проверка")
    hs.add_method(src, "cfg", "Склад", "Остатки", "GetStocks", synonyms={"ru": "Get stocks"})
    b = path.read_bytes()
    assert b.startswith(b"\xef\xbb\xbf") and b.count(b"\n") == b.count(b"\r\n")
    text = read(path).replace("\r\n", "\n")
    first = ("\t\t<ChildObjects>\n\t\t\t<URLTemplate uuid=\"U\">\n\t\t\t\t<Properties>\n\t\t\t\t\t<Name>Остатки</Name>\n"
             "\t\t\t\t\t<Synonym>\n\t\t\t\t\t\t<v8:item>\n\t\t\t\t\t\t\t<v8:lang>ru</v8:lang>\n"
             "\t\t\t\t\t\t\t<v8:content>Остатки</v8:content>\n\t\t\t\t\t\t</v8:item>\n\t\t\t\t\t</Synonym>\n"
             "\t\t\t\t\t<Comment/>\n\t\t\t\t\t<Template>/stocks</Template>\n\t\t\t\t</Properties>\n"
             "\t\t\t\t<ChildObjects>\n\t\t\t\t\t<Method uuid=\"U\">\n\t\t\t\t\t\t<Properties>\n"
             "\t\t\t\t\t\t\t<Name>GetStocks</Name>\n")
    assert first in UUID.sub("U", text)
    assert ("\t\t\t\t\t\t\t<Comment/>\n\t\t\t\t\t\t\t<HTTPMethod>GET</HTTPMethod>\n"
            "\t\t\t\t\t\t\t<Handler>ОстаткиGetStocks</Handler>\n\t\t\t\t\t\t</Properties>\n\t\t\t\t\t</Method>\n"
            "\t\t\t\t</ChildObjects>\n\t\t\t</URLTemplate>\n\t\t\t<URLTemplate") in text
    assert ("\t\t\t\t\t\t\t<Name>Проверка</Name>\n\t\t\t\t\t\t\t<Synonym/>\n\t\t\t\t\t\t\t<Comment/>\n"
            "\t\t\t\t\t\t\t<HTTPMethod>GET</HTTPMethod>\n\t\t\t\t\t\t\t<Handler>ПингПроверка</Handler>\n") in text
    assert text.endswith("\t\t\t\t</ChildObjects>\n\t\t\t</URLTemplate>\n\t\t</ChildObjects>\n"
                         "\t</HTTPService>\n</MetaDataObject>")


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_service_refusals(tmp_path, fmt, capsys):
    src, path = _service(tmp_path, fmt)
    with pytest.raises(OpPreconditionError, match="--root-url"):
        obj.add(src, "HTTPService", "Второй", {}, http=hs.HttpService("/wms"))
    with pytest.raises(OpPreconditionError, match="только для HTTP-сервиса"):
        obj.add(src, "HTTPService", "Второй", {})
    with pytest.raises(OpPreconditionError, match="начинается с '/'"):
        hs.add_template(src, fmt, "Склад", "Т", "stocks")
    hs.add_template(src, fmt, "Склад", "Т", "/t")
    with pytest.raises(OpPreconditionError, match="уже есть"):
        hs.add_template(src, fmt, "Склад", "Т", "/t2")
    with pytest.raises(OpPreconditionError, match="шаблона Нет"):
        hs.add_method(src, fmt, "Склад", "Нет", "GET")
    with pytest.raises(OpPreconditionError, match="--http"):
        hs.add_method(src, fmt, "Склад", "Т", "М", "FETCH")
    with pytest.raises(OpPreconditionError, match="код языка"):
        hs.add_template(src, fmt, "Склад", "Я", "/y", {"r<u": "x"})
    with pytest.raises(OpPreconditionError, match="HTTP-сервиса Другой нет"):
        hs.add_template(src, fmt, "Другой", "Т", "/t")
    hs.add_method(src, fmt, "Склад", "Т", "М")
    assert "нет функции ТМ(Запрос)" in capsys.readouterr().err
    with pytest.raises(OpPreconditionError, match="метод М у шаблона Т уже есть"):
        hs.add_method(src, fmt, "Склад", "Т", "М")


def test_handler_present_no_warning(tmp_path, capsys):
    src, path = _service(tmp_path, "edt")
    hs.add_template(src, "edt", "Склад", "Т", "/t")
    (path.parent / "Module.bsl").write_text("Функция ТМ(Запрос)\nКонецФункции\n", encoding="utf-8")
    hs.add_method(src, "edt", "Склад", "Т", "М")
    assert "нет функции" not in capsys.readouterr().err


# ---------- роль ----------

@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_role_with_rights_from_scratch(tmp_path, fmt):
    src = project(tmp_path, fmt)
    obj.add(src, "Роль", "ДоступСклад", {"ru": "Доступ склад"})
    rights = (src / "Roles" / "ДоступСклад" / ("Rights.rights" if fmt == "edt" else "Ext/Rights.xml"))
    assert rights.is_file()
    ref = "HTTPService.Склад.URLTemplate.Т.Method.М"
    grant_right(rights, ref, "Use")
    grant_right(rights, "Catalog.Товары", "Read")
    grant_right(rights, ref, "Use")                                          # идемпотентно
    text = read(rights).lstrip("\ufeff")
    assert ("\t<independentRightsOfChildObjects>false</independentRightsOfChildObjects>\n\t<object>\n"
            f"\t\t<name>{ref}</name>\n\t\t<right>\n\t\t\t<name>Use</name>\n\t\t\t<value>true</value>\n"
            "\t\t</right>\n\t</object>\n\t<object>\n\t\t<name>Catalog.Товары</name>\n") in text
    assert text.endswith("\t</object>\n</Rights>\n" if fmt == "edt" else "\t</object>\n</Rights>")
    assert text.count("<object>") == 2


def test_role_first_right_keeps_crlf(tmp_path):
    src = project(tmp_path, "cfg")
    obj.add(src, "Role", "Р", {})
    rights = src / "Roles" / "Р" / "Ext" / "Rights.xml"
    rights.write_bytes(rights.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    grant_right(rights, "Catalog.Товары", "Read")
    b = rights.read_bytes()
    assert b.count(b"\n") == b.count(b"\r\n")


@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_delete_service_refused_while_role_grants_it(tmp_path, fmt):
    src, path = _service(tmp_path, fmt)
    hs.add_template(src, fmt, "Склад", "Т", "/t")
    hs.add_method(src, fmt, "Склад", "Т", "М")
    obj.add(src, "Role", "Р", {})
    rights = src / "Roles" / "Р" / ("Rights.rights" if fmt == "edt" else "Ext/Rights.xml")
    grant_right(rights, "HTTPService.Склад.URLTemplate.Т.Method.М", "Use")
    with pytest.raises(OpPreconditionError, match="есть ссылки"):
        obj.delete(src, "HTTPService.Склад")
    obj.delete(src, "Role.Р")
    assert not (src / "Roles" / "Р").exists()
    obj.delete(src, "HTTPСервис.Склад")
    assert not path.exists()


# ---------- общая форма ----------

@pytest.mark.parametrize("fmt", ["edt", "cfg"])
def test_common_form_with_form_file(tmp_path, fmt):
    src = project(tmp_path, fmt)
    path = obj.add(src, "ОбщаяФорма", "Настройки", {"ru": "Настройки"})
    form = src / "CommonForms" / "Настройки" / ("Form.form" if fmt == "edt" else "Ext/Form.xml")
    assert norm(read(form)) == norm(read(FIX / "ide" / fmt / ("CommonForm.form" if fmt == "edt"
                                                               else "CommonForm.Form.xml")))
    assert form.read_bytes().startswith(b"\xef\xbb\xbf") == (fmt == "cfg")
    assert "<Name>Настройки</Name>" in read(path) or "<name>Настройки</name>" in read(path)
    obj.delete(src, "CommonForm.Настройки")
    assert not (src / "CommonForms" / "Настройки").exists()


def test_edt_output_equals_edt_import_of_cfg_output(tmp_path):
    """Движок собрал проект Конфигуратора, EDT 2025.2.6.4 импортировал его без замечаний — файлы EDT
    (`fixtures/objects/edt_from_cfg`) совпадают с тем, что движок пишет в формате EDT из тех же данных."""
    src = project(tmp_path, "edt")
    obj.add(src, "Catalog", "Товары", {"ru": "Товары"})
    obj.add(src, "HTTPService", "Склад", {"ru": "Склад"}, http=hs.HttpService("wms"))
    hs.add_template(src, "edt", "Склад", "Остатки", "/stocks/{Склад}", {"ru": "Остатки"})
    hs.add_method(src, "edt", "Склад", "Остатки", "Получить")
    hs.add_method(src, "edt", "Склад", "Остатки", "Записать", "POST")
    hs.add_template(src, "edt", "Склад", "Пинг", "/ping")
    obj.add(src, "Role", "ДоступСклад", {"ru": "Доступ склад"})
    rights = src / "Roles" / "ДоступСклад" / "Rights.rights"
    grant_right(rights, "HTTPService.Склад.URLTemplate.Остатки.Method.Получить", "Use")
    grant_right(rights, "Catalog.Товары", "Read")
    obj.add(src, "CommonForm", "Настройки", {"ru": "Настройки"})
    ref = FIX / "edt_from_cfg"
    for p in ref.rglob("*.*"):
        assert norm(read(src / p.relative_to(ref))) == norm(read(p)), p.name
