"""Маска onec-data: налоговые номера и телефоны слитно (9-14 цифр) скрываются под нейтральным ключом. Все примеры вымышленные."""
import importlib
import sys
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1] / "mcp"


@pytest.fixture()
def mod(monkeypatch):
    monkeypatch.delenv("ONEC_DATA_MASK_OFF", raising=False)
    monkeypatch.delenv("ONEC_DATA_MASK_FIELDS", raising=False)
    sys.path.insert(0, str(MCP_DIR))
    return importlib.reload(importlib.import_module("onec_data_mcp"))


@pytest.mark.parametrize("number", ["123456789", "12345678901", "1234567890123", "12345678901234"])
def test_long_digit_runs_are_masked(mod, number):
    out = mod.mask_rows([{"Значение": number, "Текст": f"номер {number} в строке"}])[0]
    assert number not in out["Значение"] and number not in out["Текст"]


@pytest.mark.parametrize("text", ["контакт,123456789", "a;123456789;b", "ИНН: 12345678901", "(123456789)"])
def test_digits_after_separator_are_masked(mod, text):
    digits = "".join(ch for ch in text if ch.isdigit())
    out = mod.mask_rows([{"Значение": text}])[0]["Значение"]
    assert digits not in out


def test_masked_text_keeps_surrounding_words(mod):
    out = mod.mask_rows([{"Значение": "номер 123456789 в строке"}])[0]["Значение"]
    assert out.startswith("номер ") and out.endswith(" в строке") and "123456789" not in out


@pytest.mark.parametrize("value", ["12345678", "20261204", "123456789.50", "1234567890123.5", "заказ 123456789012345 доставлен"])
def test_short_decimal_and_longest_runs_stay_open(mod, value):
    assert mod.mask_rows([{"Значение": value}])[0]["Значение"] == value
