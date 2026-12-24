"""Справочник БСП «Дополнительные отчёты и обработки»: list / fetch / update через смоук-раннер.

Раннер подменён: `bsp._smoke` получает текст сценария и возвращает отчёт, как `run_smoke` после `__SMOKE_OK__`.
"""
import base64
import hashlib

import pytest

from onec_metadata.apply import bsp
from onec_metadata.apply.dumpload import ApplyError
from onec_metadata.apply.smoke import _RETURN_RE, _code_only

OLD, NEW = b"old-epf" * 50, bytes(range(256)) * 4


def b64_report(data: bytes) -> str:
    text = base64.b64encode(data).decode()
    # раннер и консоль могут переносить строки; после отчёта бывает хвост предполёта
    return f"{bsp.B64_BEGIN}{text[:60]}\r\n{text[60:]}\n{bsp.B64_END}\n[предполёт] база не в списке масок"


class FakeBase:
    """Справочник из одного элемента: fetch отдаёт текущие байты, update их заменяет."""

    def __init__(self, stored: bytes, fail_update: str | None = None, store_other: bytes | None = None):
        self.stored, self.fail_update, self.store_other = stored, fail_update, store_other
        self.scenarios = []

    def __call__(self, r, ib, user, pwd, scenario, *, epf, workdir, timeout):
        self.scenarios.append(scenario)
        if "ЗарегистрироватьОбработку" in scenario:
            if self.fail_update:
                raise ApplyError(f"smoke: файл-результат содержит FAIL: {self.fail_update}")
            b64 = scenario.split("Base64Значение(", 1)[1].split(")", 1)[0].strip('"')
            self.stored = self.store_other or base64.b64decode(b64)
            return "Обновлено: Обработка | версия 1.0 -> 1.1 | ответственный Робот"
        if "ХранилищеОбработки.Получить" in scenario:
            return b64_report(self.stored)
        raise AssertionError("неожиданный сценарий")


def update(fake, tmp_path, monkeypatch, data=NEW):
    monkeypatch.setattr(bsp, "_smoke", fake)
    return bsp.update_external(None, "srv\\base", "u", "p", data=data, object_name="МояОбработка",
                               file_name="Моя.epf", is_report=False, backup=tmp_path / "b" / "old.epf",
                               epf="R.epf", workdir="W")


def test_b64_from_report_ignores_line_breaks_and_tail():
    assert bsp.b64_from_report("[ok]\n" + b64_report(NEW)) == NEW
    with pytest.raises(ApplyError, match="нет двоичных данных"):
        bsp.b64_from_report("__SMOKE_OK__ пусто")


def test_bsl_string_doubles_quotes():
    assert bsp.bsl_str('ТОО "KZ"') == '"ТОО ""KZ"""'
    assert 'ИмяОбъекта = "А""Б";' in bsp.fetch_scenario('А"Б')


@pytest.mark.parametrize("scenario", [bsp.list_scenario("x"), bsp.fetch_scenario("X"),
                                      bsp.update_scenario("X", NEW, file_name="x.epf", is_report=True)])
def test_scenarios_have_no_return(scenario):
    # сценарий идёт через Выполнить(): Возврат не компилируется и роняет весь прогон
    assert not _RETURN_RE.search(_code_only(scenario))


def test_update_scenario_keeps_scheduled_job_binding():
    s = bsp.update_scenario("X", NEW, file_name="x.epf", is_report=False)
    assert s.index("Задания.Вставить") < s.index("ЗарегистрироватьОбработку") < s.index("К.РегламентноеЗаданиеGUID = GUID")
    # пропала команда с регзаданием — исключение до записи
    assert s.index("Задания.Количество() > 0") < s.index("Объект.Записать()")
    assert '"ЭтоОтчет", Ложь' in s and '"ИмяФайла", "x.epf"' in s


def test_list_parses_rows(monkeypatch):
    report = ("\n" + bsp._ROW + "\t".join(["Обр1", "Обработка 1", "1.0", "a.epf", "Дополнительная обработка",
                                           "Используется", "Нет", "Админ"])
              + "\nпосторонняя строка\n" + bsp._ROW + "Обр2\tОбработка 2")
    monkeypatch.setattr(bsp, "_smoke", lambda *a, **k: report)
    rows = bsp.list_external(None, "ib", "u", "p", epf="R", workdir="W", flt="Обр")
    assert rows[0]["ИмяОбъекта"] == "Обр1" and rows[0]["Ответственный"] == "Админ"
    assert rows[1] == {"ИмяОбъекта": "Обр2", "Наименование": "Обработка 2"}


def test_update_same_hash_writes_nothing(tmp_path, monkeypatch):
    fake = FakeBase(NEW)
    res = update(fake, tmp_path, monkeypatch)
    assert not res.changed and res.backup.read_bytes() == NEW
    assert len(fake.scenarios) == 1 and "ЗарегистрироватьОбработку" not in fake.scenarios[0]


def test_update_backs_up_registers_and_checks_hash(tmp_path, monkeypatch):
    fake = FakeBase(OLD)
    res = update(fake, tmp_path, monkeypatch)
    assert res.changed and res.backup.read_bytes() == OLD and fake.stored == NEW
    assert res.sha256 == hashlib.sha256(NEW).hexdigest() and "1.0 -> 1.1" in res.report
    assert [("ХранилищеОбработки.Получить" in s, "Зарегистрировать" in s) for s in fake.scenarios] == [
        (True, False), (False, True), (True, False)]


def test_update_fails_when_base_holds_other_file(tmp_path, monkeypatch):
    with pytest.raises(ApplyError, match="после обновления в базе другой файл"):
        update(FakeBase(OLD, store_other=b"other"), tmp_path, monkeypatch)


def test_update_refusal_keeps_backup_and_skips_check(tmp_path, monkeypatch):
    fake = FakeBase(OLD, fail_update="В новой версии нет команд с регламентным заданием (ВЫГРУЗКА;)")
    with pytest.raises(ApplyError, match="регламентным заданием"):
        update(fake, tmp_path, monkeypatch)
    assert (tmp_path / "b" / "old.epf").read_bytes() == OLD and len(fake.scenarios) == 2


def test_update_never_overwrites_existing_backup(tmp_path, monkeypatch):
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "old.epf").write_bytes(b"first backup")
    with pytest.raises(FileExistsError):
        update(FakeBase(OLD), tmp_path, monkeypatch)
    assert (tmp_path / "b" / "old.epf").read_bytes() == b"first backup"
