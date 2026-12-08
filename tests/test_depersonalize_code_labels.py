"""Метки в коде, JSON и командах: __EMAIL_1__ без скобок, в тексте [EMAIL_1]. Карта всегда в виде [EMAIL_1], возврат принимает обе формы.
DISCIPLINE_ALLOW_TEST_EDIT: новый файл тестов, разрешение владельца 08.12.2026."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import depersonalize as d  # noqa: E402


def run(text, kind, lang="generic"):
    return d.depersonalize(text, kind=kind, lang=lang, destination="local", ner="off")


def test_code_label_without_brackets_and_restore():
    src = 'x = "почта u1@example.com"\n'
    r = run(src, "code", "python")
    assert r.ok and r.clean == 'x = "почта __EMAIL_1__"\n', r.clean
    assert set(r.mapping) == {"[EMAIL_1]"} and d.restore(r.clean, r.mapping) == src


def test_text_keeps_brackets_json_gets_code_label():
    assert run("почта u1@example.com", "text").clean == "почта [EMAIL_1]"
    assert json.loads(run('{"m": "u1@example.com"}', "json").clean)["m"] == "__EMAIL_1__"


def test_damaged_or_glued_code_label_is_not_complete():
    m = {"[EMAIL_1]": "u1@example.com"}
    assert d.restore_checked("send __EMAIL_1__", m).complete
    for bad in ("send __EMAIL_1_", "send __email_1__", "x__EMAIL_1__y"):
        rr = d.restore_checked(bad, m)
        assert not rr.complete and rr.damaged and "u1@example.com" not in rr.text, bad
