"""doctor: флаг JVM, с которым EDT падает (JDK-8333356), находится в products.json лаунчера."""
import importlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
doctor = importlib.import_module("doctor")


def _products(tmp_path, args):
    p = tmp_path / "products.json"
    p.write_text(json.dumps({"version": 1, "data": [{"name": "epp.package.1cedt", "args": args}]}),
                 encoding="utf-8")
    return p


def test_string_dedup_flag_warned(tmp_path):
    [(level, _, text)] = doctor.check_edt_jvm_flags(_products(tmp_path, ["-Xmx8G", "-XX:+UseStringDeduplication"]))
    assert level == doctor.WARN and "JDK-8333356" in text


def test_clean_args_ok(tmp_path):
    [(level, _, _)] = doctor.check_edt_jvm_flags(_products(tmp_path, ["-Xmx8G", "-XX:+UseG1GC"]))
    assert level == doctor.OK


def test_no_launcher_silent(tmp_path):
    assert doctor.check_edt_jvm_flags(tmp_path / "нет.json") == []


@pytest.mark.parametrize("content", [
    "[]", "null", "1", '"x"', "{}", '{"data": null}', '{"data": {"name": "a"}}', '{"data": "x"}', '{"data": [null]}',
    '{"data": ["x"]}', '{"data": [{}]}', '{"data": [{"name": "a", "args": "-XX:+UseG1GC"}]}',
    '{"data": [{"args": {"a": 1}}]}', "{", ""])
def test_unexpected_products_json_is_warning(tmp_path, content):
    p = tmp_path / "products.json"
    p.write_text(content, encoding="utf-8")
    [(level, _, text)] = doctor.check_edt_jvm_flags(p)
    assert level == doctor.WARN and "products.json" in text


def test_product_name_of_unexpected_type_does_not_break(tmp_path):
    p = tmp_path / "products.json"
    p.write_text(json.dumps({"data": [{"name": 5, "args": [1, doctor.EDT_BAD_JVM_FLAG]}, {"args": []}]}), encoding="utf-8")
    [(level, _, text)] = doctor.check_edt_jvm_flags(p)
    assert level == doctor.WARN and "у 5 " in text


def test_invalid_product_does_not_hide_flag_in_other_product(tmp_path: Path) -> None:
    p = tmp_path / "products.json"
    p.write_text(json.dumps({"data": [None, {"name": "Synthetic EDT", "args": ["-XX:+UseStringDeduplication"]}]}),
                 encoding="utf-8")
    results = doctor.check_edt_jvm_flags(p)
    assert [level for level, _, _ in results] == [doctor.WARN, doctor.WARN]
    assert any("products.json" in text for _, _, text in results)
    assert any("Synthetic EDT" in text and "-XX:+UseStringDeduplication" in text for _, _, text in results)
