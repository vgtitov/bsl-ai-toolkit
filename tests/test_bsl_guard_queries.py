"""Запросы: обороты без периода (BSL и СКД), соединения в схемах СКД."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("bsl_guard_q", ROOT / "scripts" / "bsl_guard.py")
g = importlib.util.module_from_spec(_spec)
import sys  # noqa: E402
sys.modules[_spec.name] = g
_spec.loader.exec_module(g)

HEAD = '<?xml version="1.0"?>\n<DataCompositionSchema>\n<dataSet>\n<query>'


def dcs(query):
    return [(f.code, f.line) for f in g.scan_dcs_text(HEAD + query + "</query>\n</dataSet></DataCompositionSchema>")]


def test_turnovers_without_period_in_bsl_and_dcs():
    q = "ВЫБРАТЬ Т.Товар ИЗ\n{}РегистрНакопления.Продажи.Обороты(, , Регистратор, ) КАК Т"
    code = 'Процедура А()\n\tЗапрос.Текст = "' + q.format("|") + '";\nКонецПроцедуры\n'
    found = [f for f in g.scan_text(code) if f.code == "query-turnovers-unbounded"]
    assert [(f.line, f.severity) for f in found] == [(3, g.WARNING)]
    assert dcs(q.format("")) == [("query-turnovers-unbounded", 5)]


def test_bsl_query_slashes_in_literal_do_not_hide_turnovers() -> None:
    source = ('Процедура Тест()\n'
              '    Запрос.Текст = "ВЫБРАТЬ ""a//b"" ИЗ '
              'РегистрНакопления.Продажи.Обороты(, , Регистратор, ) КАК Т";\n'
              'КонецПроцедуры\n')
    assert [(f.code, f.line) for f in g.scan_text(source)] == [("query-turnovers-unbounded", 2)]


def test_turnovers_with_any_bound_are_silent():
    for args in ("&amp;Начало, &amp;Конец, Регистратор, ", ", , Регистратор, Склад = &amp;Склад", ", , , ", "",
                 "{(&amp;Начало)}, {(&amp;Конец)}, Регистратор, ", ", , Авто, {(Склад).*}"):
        assert dcs(f"ВЫБРАТЬ 1 ИЗ РегистрНакопления.Продажи.Обороты({args}) КАК Т") == [], args


def test_dcs_declared_period_alone_does_not_silence_warning() -> None:
    q = "ВЫБРАТЬ 1 ИЗ РегистрНакопления.П.Обороты(, , Регистратор, ) КАК Т"
    params = "".join(f"<parameter>\n<name>{n}</name></parameter>" for n in ("НачалоПериода", "КонецПериода"))
    codes = lambda text: [f.code for f in g.scan_dcs_text(text)]  # noqa: E731
    assert codes(HEAD + q + "</query></dataSet>" + params) == ["query-turnovers-unbounded"]
    assert codes(HEAD + q + "</query><autoFillFields>false</autoFillFields></dataSet>" + params) == [
        "query-turnovers-unbounded"]


def test_dcs_period_is_judged_per_data_set() -> None:
    """Явный период в одном наборе не ограничивает запрос другого набора."""
    params = "".join(f"<parameter>\n<name>{n}</name></parameter>" for n in ("НачалоПериода", "КонецПериода"))
    q = "ВЫБРАТЬ 1 ИЗ\nРегистрНакопления.{}.Обороты({}, {}, Регистратор, ) КАК Т</query></dataSet>\n"
    text = (HEAD + q.format("Первый", "&amp;НачалоПериода", "&amp;КонецПериода") + "<dataSet><query>"
            + q.format("Второй", "", "") + params + "</DataCompositionSchema>")
    assert [(f.code, f.line) for f in g.scan_dcs_text(text)] == [("query-turnovers-unbounded", 7)]


def test_join_with_subquery_both_sides():
    right = ("ВЫБРАТЬ 1 ИЗ Документ.А КАК А\nЛЕВОЕ СОЕДИНЕНИЕ (ВЫБРАТЬ Б.X ИЗ Б КАК Б ОБЪЕДИНИТЬ ВСЕ ВЫБРАТЬ Г.X ИЗ Г КАК Г) КАК П"
             "\nПО А.X = П.X")
    assert dcs(right) == [("query-join-subquery", 5)]
    left = "ВЫБРАТЬ 1 ИЗ\n(ВЫБРАТЬ Б.X ИЗ Б КАК Б) КАК П\nВНУТРЕННЕЕ СОЕДИНЕНИЕ Документ.А КАК А ПО А.X = П.X"
    assert dcs(left) == [("query-join-subquery", 5)]


def test_join_with_virtual_table():
    q = "ВЫБРАТЬ 1 ИЗ Документ.А КАК А\nЛЕВОЕ СОЕДИНЕНИЕ РегистрСведений.Цены.СрезПоследних(&amp;Дата, ) КАК Ц ПО А.X = Ц.X"
    assert dcs(q) == [("query-join-virtual-table", 5)]


def test_correct_queries_are_silent():
    assert dcs("ВЫБРАТЬ А.X ПОМЕСТИТЬ ВТ ИЗ (ВЫБРАТЬ Б.X ИЗ Б КАК Б) КАК А;\n"
               "ВЫБРАТЬ 1 ИЗ ВТ КАК ВТ ЛЕВОЕ СОЕДИНЕНИЕ РегистрСведений.Цены КАК Ц ПО ВТ.X = Ц.X\n"
               "ГДЕ ВТ.X В (ВЫБРАТЬ К.X ИЗ К КАК К) // СОЕДИНЕНИЕ (ВЫБРАТЬ") == []


def test_ignore_with_reason_in_query_comment():
    q = ("ВЫБРАТЬ 1 ИЗ РегистрНакопления.П.Обороты(, , Регистратор, ) КАК Т "
         "// bsl-guard: ignore query-turnovers-unbounded - регистр на сто записей")
    assert dcs(q) == []


def test_dcs_ignore_does_not_hide_warning_from_peer_on_same_line() -> None:
    query = "ВЫБРАТЬ 1 ИЗ РегистрНакопления.П.Обороты(, , Регистратор, ) КАК Т"
    ignored = query + " // bsl-guard: ignore query-turnovers-unbounded - стенд"
    xml = HEAD + ignored + "</query></dataSet><dataSet><query>" + query + "</query></dataSet></DataCompositionSchema>"
    assert [(f.code, f.line) for f in g.scan_dcs_text(xml)] == [("query-turnovers-unbounded", 4)]


def test_dcs_alias_check_distinguishes_literals_from_query_syntax() -> None:
    assert dcs('ВЫБРАТЬ "КАК Где" КАК Название') == []
    assert dcs('ВЫБРАТЬ "текст // ещё текст" КАК Где') == [("query-alias-keyword", 4)]


def test_dcs_skips_commented_queries_and_preserves_active_line_numbers() -> None:
    xml = ("<DataCompositionSchema>\n<!--\n<query>ВЫБРАТЬ 1 КАК Где</query>\n-->\n"
           "<dataSet><query>ВЫБРАТЬ 1 КАК Где</query></dataSet>\n</DataCompositionSchema>")
    assert [(f.code, f.line) for f in g.scan_dcs_text(xml)] == [("query-alias-keyword", 5)]


def test_dcs_encoded_newline_keeps_physical_xml_line() -> None:
    assert dcs("SELECT 1&#10;AS Where") == [("query-alias-keyword", 4)]
    assert dcs("SELECT 1&#xA;\nAS Where") == [("query-alias-keyword", 5)]


def test_dcs_query_ignores_close_tag_in_cdata() -> None:
    xml = ('<DataCompositionSchema xmlns:d="urn:example:dcs">\n'
           '<d:query><![CDATA[SELECT "</d:query>"\nAS Where]]></d:query>\n'
           '</DataCompositionSchema>')
    assert [(f.code, f.line) for f in g.scan_dcs_text(xml)] == [("query-alias-keyword", 3)]


def test_dcs_xml_comment_does_not_end_query_comment_or_shift_alias() -> None:
    assert dcs("SELECT 1 // explanation <!-- inside\n XML --> AS Where") == []
    assert dcs("SELECT 1 <!-- inside\n XML --> AS Where") == [("query-alias-keyword", 5)]
    assert dcs("SELECT 1 AS Whe<!-- inside\n XML -->re") == [("query-alias-keyword", 4)]


def test_dcs_encoded_carriage_return_ends_inline_ignore() -> None:
    assert dcs("SELECT 1 // bsl-guard: ignore query-alias-keyword - стенд&#13; AS Where") == [
        ("query-alias-keyword", 4)]


def test_dcs_encoded_crlf_is_one_logical_line_break_for_standalone_ignore() -> None:
    for ending in ("&#13;&#10;", "&#13;\n", "\r\n"):
        assert dcs("SELECT 1\n// bsl-guard: ignore query-alias-keyword - стенд" + ending + " AS Where") == []


def test_dcs_query_with_local_namespace_declaration_is_scanned() -> None:
    xml = '<DataCompositionSchema><query xmlns="urn:example:dcs">SELECT 1 AS Where</query></DataCompositionSchema>'
    assert [(f.code, f.line) for f in g.scan_dcs_text(xml)] == [("query-alias-keyword", 1)]


def test_template_xml_is_scanned_only_for_dcs(tmp_path):
    q = HEAD + "ВЫБРАТЬ 1 ИЗ РегистрНакопления.П.Обороты(, , Запись, ) КАК Т</query></dataSet></DataCompositionSchema>"
    for name, text in (("a", q), ("b", q.replace("DataCompositionSchema", "SpreadsheetDocument"))):
        (tmp_path / name).mkdir()
        (tmp_path / name / "Template.xml").write_text(text, encoding="utf-8")
    assert [Path(f.file).parent.name for f in g.scan_paths([tmp_path])] == ["a"]
