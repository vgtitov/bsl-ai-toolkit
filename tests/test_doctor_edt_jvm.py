"""doctor: флаг JVM, с которым EDT падает (JDK-8333356), находится в products.json лаунчера."""
import importlib
import json
import sys
from pathlib import Path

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
