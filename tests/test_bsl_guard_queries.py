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


def test_turnovers_with_any_bound_are_silent():
    for args in ("&amp;Начало, &amp;Конец, Регистратор, ", ", , Регистратор, Склад = &amp;Склад", ", , , ", "",
                 "{(&amp;Начало)}, {(&amp;Конец)}, Регистратор, ", ", , Авто, {(Склад).*}"):
        assert dcs(f"ВЫБРАТЬ 1 ИЗ РегистрНакопления.Продажи.Обороты({args}) КАК Т") == [], args


def test_dcs_standard_period_parameters_are_filled_by_composer():
    q = "ВЫБРАТЬ 1 ИЗ РегистрНакопления.П.Обороты(, , Регистратор, ) КАК Т"
    params = "".join(f"<parameter>\n<name>{n}</name></parameter>" for n in ("НачалоПериода", "КонецПериода"))
    codes = lambda text: [f.code for f in g.scan_dcs_text(text)]  # noqa: E731
    assert codes(HEAD + q + "</query></dataSet>" + params) == []
    assert codes(HEAD + q + "</query><autoFillFields>false</autoFillFields></dataSet>" + params) == [
        "query-turnovers-unbounded"]


def test_dcs_period_is_judged_per_data_set():
    """Два набора, автозаполнение выключено у одного: предупреждение остаётся у него и только у него."""
    params = "".join(f"<parameter>\n<name>{n}</name></parameter>" for n in ("НачалоПериода", "КонецПериода"))
    q = "ВЫБРАТЬ 1 ИЗ\nРегистрНакопления.{}.Обороты(, , Регистратор, ) КАК Т</query>{}</dataSet>\n"
    off = "<autoFillFields>false</autoFillFields>"
    for flags, expected in ((("", off), ["Второй"]), ((off, ""), ["Первый"]), ((off, off), ["Первый", "Второй"]),
                            (("", ""), [])):
        text = (HEAD + q.format("Первый", flags[0]) + "<dataSet><query>" + q.format("Второй", flags[1])
                + params + "</DataCompositionSchema>")
        lines = text.split("\n")
        found = g.scan_dcs_text(text)
        assert {f.code for f in found} <= {"query-turnovers-unbounded"}
        assert [n for f in found for n in ("Первый", "Второй") if f".{n}." in lines[f.line - 1]] == expected, flags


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


def test_template_xml_is_scanned_only_for_dcs(tmp_path):
    q = HEAD + "ВЫБРАТЬ 1 ИЗ РегистрНакопления.П.Обороты(, , Запись, ) КАК Т</query></dataSet></DataCompositionSchema>"
    for name, text in (("a", q), ("b", q.replace("DataCompositionSchema", "SpreadsheetDocument"))):
        (tmp_path / name).mkdir()
        (tmp_path / name / "Template.xml").write_text(text, encoding="utf-8")
    assert [Path(f.file).parent.name for f in g.scan_paths([tmp_path])] == ["a"]
