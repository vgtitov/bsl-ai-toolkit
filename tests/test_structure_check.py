"""structure_check: когда раздел пора группировать."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import structure_check as sc  # noqa: E402


def test_short_homogeneous_section_untouched():
    assert sc.analyze("Раздел", ["Постановка 1", "Постановка 2", "План"])["verdict"] == "не трогать"


def test_mixed_section_gets_grouped():
    names = ["Архитектура обмена", "Решение по справочникам", "Итоги встречи 01.10", "Технический проект модуля",
             "Технический проект сервиса", "Контракт API и пакет", "Задача разработчику на октябрь",
             "Постановка аналитику", "План, оценка и риски", "Руководство аналитику", "Факты по коду"]
    r = sc.analyze("Интеграция", names)
    assert r["verdict"] == "сгруппировать" and len(r["groups"]) >= 3


def test_many_unknown_names_ask_to_rename():
    assert sc.analyze("Папка", [f"Файл {i}" for i in range(10)])["verdict"] == "уточнить названия"


def test_same_type_long_list_not_grouped():
    r = sc.analyze("Постановки", [f"Постановка {i}" for i in range(12)])
    assert r["verdict"] == "не трогать" and r["too_big"] == ["Задачи и планирование"]


def _run_cli(*args, stdin=""):
    import subprocess

    return subprocess.run(
        [sys.executable, sc.__file__, *args],
        input=stdin,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        check=False,
    )


def test_cli_json_only_on_stdout():
    import json

    names = [f"Файл {i}" for i in range(10)]
    proc = _run_cli("--json", "Папка", *names)
    assert proc.returncode == 0 and not proc.stderr
    assert len(proc.stdout.splitlines()) == 1
    assert json.loads(proc.stdout) == sc.analyze("Папка", names)
    assert json.loads(proc.stdout)["verdict"] == "уточнить названия"


def test_cli_json_stdin_matches_legacy_result():
    import json

    names = ["Постановка 1", "План"]
    stdin = "  Постановка 1\n\nПлан\n"
    expected = sc.analyze("Раздел", names)
    machine = _run_cli("--json", "--stdin", "Раздел", stdin=stdin)
    legacy = _run_cli("--stdin", "Раздел", stdin=stdin)
    assert machine.returncode == legacy.returncode == 0
    assert machine.stderr == legacy.stderr == ""
    assert json.loads(machine.stdout) == expected
    assert legacy.stdout == sc.report(expected) + "\n"


def test_cli_legacy_argument_text_and_streams():
    proc = _run_cli("Раздел", "Задача", "--json")
    assert proc.returncode == 0 and not proc.stderr
    assert proc.stdout == sc.report(sc.analyze("Раздел", ["Задача", "--json"])) + "\n"
