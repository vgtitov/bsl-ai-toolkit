"""Своё значение в ЗАИМСТВОВАННОЕ перечисление расширение молча не применяет — движок отказывает."""
import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def _adopted(tmp_path, name, marker):
    p = tmp_path / name
    shutil.copy(FIXTURES / name, p)
    text = p.read_text(encoding="utf-8-sig")
    p.write_text(text.replace("</Properties>", marker + "</Properties>", 1)
                 if name.endswith(".xml") else text.replace("<name>", marker + "<name>", 1),
                 encoding="utf-8")
    return p


@pytest.mark.parametrize("name, marker", [
    ("enum.xml", "<ObjectBelonging>Adopted</ObjectBelonging>"),
    ("enum.mdo", "<objectBelonging>Adopted</objectBelonging>"),
])
def test_enum_value_into_adopted_enum_refused(tmp_path, name, marker):
    from onec_metadata.ops import OpPreconditionError
    from onec_metadata.ops.add_child import add_child

    p = _adopted(tmp_path, name, marker)
    before = p.read_bytes()
    with pytest.raises(OpPreconditionError, match="ЗАИМСТВОВАННОЕ"):
        add_child(p, kind="EnumValue", name="Новое", synonym="Новое")
    assert p.read_bytes() == before
