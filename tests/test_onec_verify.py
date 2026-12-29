# DISCIPLINE_ALLOW_TEST_EDIT: новый тест — CLI лестницы тестирования (ступени 1–2)
"""onec_verify — CLI ступеней 1–2: разбор аргументов, выбор транспорта, рабочий каталог.

Запуск платформы не мокается «насквозь»: подменяются ровно точки выхода наружу
(check_config / smoke), проверяется, ЧТО им передали.
"""
import importlib
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"

# DISCIPLINE_ALLOW_TEST_EDIT: общая константа вместо литералов с диском D:
# Строка соединения серверной базы — не путь, к ФС и к дискам отношения не имеет.
# Реальные каталоги в тестах берём ТОЛЬКО из tmp_path: диска D: на машине может не быть,
# как и вообще букв дисков (Linux/macOS).
SERVER_BASE = "srv-1c\\ERP_Test"
BIN_STUB = "1cv8-stub"           # значение env: resolve_bin его только возвращает, не проверяет


def _load(monkeypatch):
    monkeypatch.setenv("ONEC_1CV8_BIN", BIN_STUB)   # без авто-поиска платформы
    sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.reload(importlib.import_module("onec_verify"))


def test_resolve_bin_priority(monkeypatch):
    m = _load(monkeypatch)
    assert m.resolve_bin("1cv8-explicit") == "1cv8-explicit"   # аргумент важнее env
    assert m.resolve_bin() == BIN_STUB                              # затем env


# DISCIPLINE_ALLOW_TEST_EDIT: маркер вместо литерала D:\src (диска может не быть)
def test_default_workdir_local_is_not_server_path(monkeypatch):
    """Серверный рабочий каталог локально брать нельзя — его на машине разработчика нет
    (у сервера это обычно D:\\src, но диска D: у разработчика может не быть вовсе)."""
    m = _load(monkeypatch)
    remote = "SRV_WORKDIR_MARKER"
    monkeypatch.setenv("ONEC_REMOTE_WORKDIR", remote)
    assert m.default_workdir("srv-1c").startswith(remote)   # с --host — путь сервера
    local = m.default_workdir(None)
    assert remote not in local
    assert Path(local).parent.is_dir()          # родитель существует (временный каталог)


# DISCIPLINE_ALLOW_TEST_EDIT: убираю привязку к диску D: и реальный вызов ssh из теста
def test_check_uses_local_runner_without_host(monkeypatch, tmp_path):
    m = _load(monkeypatch)
    seen = {}

    import onec_metadata.apply.external as ext
    from onec_metadata.apply.runner import LocalRunner

    def fake_check(r, ib, user, pwd, *, ext=None, modes=None, log=None):
        seen.update(runner=r, ib=ib, ext=ext, log=log)

    monkeypatch.setattr(ext, "check_config", fake_check)
    monkeypatch.setenv("ONEC_IB_USER", "ivanov")
    monkeypatch.setenv("ONEC_IB_PASS_ERP_TEST", "secret")
    m.main(["check", "--base", SERVER_BASE, "--ext", "ai_debug",
            "--contour", "ERP_TEST", "--workdir", str(tmp_path / "wd")])

    assert isinstance(seen["runner"], LocalRunner)        # без --host — эта машина
    assert seen["ib"] == SERVER_BASE
    assert seen["ext"] == "ai_debug"
    assert "check_config.log" in seen["log"]


def test_check_with_host_uses_ssh_runner(monkeypatch, tmp_path):
    """С --host берётся SSH-раннер. Сам ssh при этом НЕ вызывается: подготовка каталога
    на сервере замокана — тест не должен зависеть ни от ssh, ни от сети."""
    m = _load(monkeypatch)
    seen = {}

    import onec_metadata.apply.external as ext
    from onec_metadata.apply.runner import Runner

    monkeypatch.setattr(Runner, "makedirs", lambda self, path, timeout=60: None)
    monkeypatch.setattr(ext, "check_config",
                        lambda r, *args, **kw: seen.update(runner=r))
    m.main(["check", "--base", SERVER_BASE, "--host", "onec-srv",
            "--workdir", str(tmp_path / "wd")])
    assert isinstance(seen["runner"], Runner) and seen["runner"].host == "onec-srv"


# DISCIPLINE_ALLOW_TEST_EDIT: -ExtendedModulesCheck по умолчанию только для расширения
def test_check_adds_extended_modules_check_by_default(monkeypatch, tmp_path):
    """Без ключа /CheckConfig пропускает `Модуль.НетТакогоМетода()` (сверено на 8.3.27:
    «Ошибок не обнаружено», с ключом — «Возможно ошибочный метод», код 101)."""
    m = _load(monkeypatch)
    seen = []

    import onec_metadata.apply.external as ext
    monkeypatch.setattr(ext, "check_config", lambda r, *a, modes=None, **kw: seen.append(modes))
    wd = str(tmp_path / "wd")
    m.main(["check", "--base", SERVER_BASE, "--ext", "x", "--workdir", wd])
    m.main(["check", "--base", SERVER_BASE, "--ext", "x", "--workdir", wd,
            "--no-extended-modules-check"])
    # основная конфигурация: шум типовой не мерили — только по явному флагу
    m.main(["check", "--base", SERVER_BASE, "--workdir", wd])
    m.main(["check", "--base", SERVER_BASE, "--workdir", wd, "--extended-modules-check"])
    flags = ["-ExtendedModulesCheck" in s for s in seen]
    assert flags == [True, False, False, True]
    assert all(set(ext.CHECK_MODES) <= set(s) for s in seen)
    with pytest.raises(SystemExit):        # взаимоисключающие флаги
        m.main(["check", "--base", SERVER_BASE, "--workdir", wd,
                "--extended-modules-check", "--no-extended-modules-check"])


def test_check_extended_flag_reaches_designer_command():
    from onec_metadata.apply.external import CHECK_MODES, EXTENDED_MODULES_CHECK, check_config

    class R:
        shell = True
        calls = []

        def run(self, cmd, timeout=600):
            self.calls.append(cmd)
            return 0, "__DSGN_OK__"

        def read_text(self, path, timeout=60):
            return ""

    r = R()
    check_config(r, SERVER_BASE, "u", "p", ext="x", modes=CHECK_MODES + (EXTENDED_MODULES_CHECK,))
    assert "/CheckConfig" in r.calls[0] and "-ExtendedModulesCheck" in r.calls[0]
    assert "-Extension x" in r.calls[0]


def test_smoke_passes_scenario_text_and_credentials(monkeypatch, tmp_path):
    m = _load(monkeypatch)
    seen = {}

    import onec_metadata.apply.smoke as smoke_mod

    # DISCIPLINE_ALLOW_TEST_EDIT: run_smoke получил параметр stall (сторож зависшего сеанса)
    def fake_run(r, ib, user, pwd, *, scenario_text, epf, workdir, timeout=900, stall=None):
        seen.update(user=user, pwd=pwd, text=scenario_text, epf=epf, timeout=timeout, stall=stall)
        return "строк: 3"

    monkeypatch.setattr(smoke_mod, "run_smoke", fake_run)
    monkeypatch.setattr(smoke_mod, "deploy_smoke_runner",
                        lambda *a, **kw: pytest.fail("без --deploy раннер не пересобирается"))
    monkeypatch.setenv("ONEC_IB_USER", "ivanov")
    monkeypatch.setenv("ONEC_IB_PASS", "common")

    scen = tmp_path / "s.bsl"
    scen.write_text('Отчет = "привет";', encoding="utf-8-sig")
    m.main(["smoke", "--base", str(tmp_path), "--scenario", str(scen),
            "--workdir", str(tmp_path / "wd"), "--timeout", "60"])

    assert seen["user"] == "ivanov" and seen["pwd"] == "common"
    assert seen["text"] == 'Отчет = "привет";'      # BOM снят при чтении сценария
    assert seen["timeout"] == 60
    # DISCIPLINE_ALLOW_TEST_EDIT: умолчание сторожа решает run_smoke по транспорту (ревью P1)
    assert seen["stall"] is None
    assert seen["epf"].endswith("СмоукРаннер.epf")


def test_smoke_negative_stall_refused(monkeypatch, tmp_path):
    m = _load(monkeypatch)
    scen = tmp_path / "s.bsl"
    scen.write_text('Отчет = "x";', encoding="utf-8")
    with pytest.raises(SystemExit):
        m.main(["smoke", "--base", str(tmp_path), "--scenario", str(scen), "--stall", "-1"])


def test_smoke_deploy_builds_runner_first(monkeypatch, tmp_path):
    m = _load(monkeypatch)
    order = []

    import onec_metadata.apply.smoke as smoke_mod

    monkeypatch.setattr(smoke_mod, "deploy_smoke_runner",
                        lambda *a, **kw: (order.append("deploy"), "epf-stub")[1])
    monkeypatch.setattr(smoke_mod, "run_smoke",
                        lambda *a, **kw: (order.append("run"), "ок")[1])
    scen = tmp_path / "s.bsl"
    scen.write_text('Отчет = "x";', encoding="utf-8")
    m.main(["smoke", "--base", str(tmp_path), "--scenario", str(scen),
            "--deploy", "--workdir", str(tmp_path / "wd")])
    assert order == ["deploy", "run"]


def test_base_is_required(monkeypatch):
    m = _load(monkeypatch)
    with pytest.raises(SystemExit):
        m.main(["check"])


# DISCIPLINE_ALLOW_TEST_EDIT: новая подкоманда epf (внешние обработки БСП)
def test_epf_fetch_saves_file(monkeypatch, tmp_path):
    m = _load(monkeypatch)
    import onec_metadata.apply.bsp as bsp
    seen = {}

    def fake_fetch(r, ib, user, pwd, *, object_name, epf, workdir, timeout):
        seen.update(ib=ib, user=user, name=object_name, epf=epf)
        return b"EPF"

    monkeypatch.setattr(bsp, "fetch_external", fake_fetch)
    monkeypatch.setenv("ONEC_IB_USER_ERP_TEST", "robot")
    monkeypatch.setenv("ONEC_IB_PASS_ERP_TEST", "x")
    out = tmp_path / "got.epf"
    m.main(["epf", "fetch", "--base", str(tmp_path), "--contour", "ERP_TEST", "--object", "Обр",
            "--out", str(out), "--workdir", str(tmp_path / "wd")])
    assert out.read_bytes() == b"EPF"
    assert seen["user"] == "robot" and seen["name"] == "Обр" and seen["epf"].endswith("СмоукРаннер.epf")


def test_epf_update_passes_file_and_backup(monkeypatch, tmp_path):
    m = _load(monkeypatch)
    import onec_metadata.apply.bsp as bsp
    seen = {}

    def fake_update(r, ib, user, pwd, **kw):
        seen.update(kw)
        return bsp.UpdateResult(True, kw["backup"], "abc", "Обновлено")

    monkeypatch.setattr(bsp, "update_external", fake_update)
    new = tmp_path / "Новая.erf"
    new.write_bytes(b"NEW")
    m.main(["epf", "update", "--base", str(tmp_path), "--epf", str(new), "--object", "Отчёт",
            "--backup-dir", str(tmp_path / "bk"), "--workdir", str(tmp_path / "wd")])
    assert seen["data"] == b"NEW" and seen["object_name"] == "Отчёт" and seen["is_report"] is True
    assert seen["file_name"] == "Новая.erf" and seen["backup"].parent == tmp_path / "bk"


def test_epf_base_required_for_database_actions(monkeypatch):
    m = _load(monkeypatch)
    with pytest.raises(SystemExit, match="нужен --base"):
        m.main(["epf", "list"])


def test_epf_uses_base_registry_rules(monkeypatch, tmp_path):
    """Имя из реестра: update без writable = true отклонён до обращения к базе, чтение работает."""
    m = _load(monkeypatch)
    import onec_metadata.apply.bsp as bsp
    import onec_metadata.apply.runner as runner
    reg = tmp_path / "bases.toml"
    reg.write_text("[bases.DEMO_RO]\nconn = 'srv\\Demo'\nssh_host = 'demo-host'\nwritable = false\n"
                   "[bases.DEMO_RW]\nconn = 'srv\\DemoRw'\nssh_host = 'demo-host'\nwritable = true\n", encoding="utf-8")
    monkeypatch.setenv("ONEC_BASES_REGISTRY", str(reg))
    for k in ("DEMO_RO", "DEMO_RW"):
        monkeypatch.setenv(f"ONEC_IB_USER_{k}", "robot")
        monkeypatch.setenv(f"ONEC_IB_PASS_{k}", "x")
    calls = []

    class R:
        def makedirs(self, *a):
            calls.append("makedirs")

    monkeypatch.setattr(runner, "make_runner", lambda host: calls.append(host) or R())
    monkeypatch.setattr(bsp, "list_external", lambda r, ib, *a, **k: calls.append(ib) or [])
    monkeypatch.setattr(bsp, "update_external", lambda r, ib, u, p, **kw: calls.append(ib)
                        or bsp.UpdateResult(False, kw["backup"], "abc"))
    new = tmp_path / "Н.epf"
    new.write_bytes(b"NEW")
    update = ["epf", "update", "--epf", str(new), "--object", "Обр", "--backup-dir", str(tmp_path), "--workdir", "W"]
    with pytest.raises(SystemExit, match="writable=true"):
        m.main([*update, "--base", "demo_ro"])
    assert calls == []
    m.main(["epf", "list", "--base", "demo_ro", "--workdir", "W"])
    m.main([*update, "--base", "demo_rw"])
    assert calls == ["demo-host", "makedirs", r"srv\Demo", "demo-host", "makedirs", r"srv\DemoRw"]


@pytest.mark.parametrize("argv", [["epf", "diff", "a.epf", "b.epf"], ["epf", "update", "--base", ".", "--epf", "a.epf"]])
def test_epf_local_dump_is_removed_on_failure(monkeypatch, tmp_path, argv):
    m = _load(monkeypatch)
    import onec_metadata.apply.runner as runner
    monkeypatch.setattr(m, "default_workdir", lambda host: str(tmp_path))
    monkeypatch.setattr(m, "resolve_bin", lambda explicit=None: "1cv8")
    monkeypatch.setattr(runner, "make_runner", lambda host: type("R", (), {"makedirs": lambda *a: None})())

    def broken(epf, dst, work):
        dst.mkdir(parents=True)
        (dst / "Модуль.bsl").write_text("код", encoding="utf-8")
        raise SystemExit("разбор не удался")

    monkeypatch.setattr(m, "epf_dump", broken)
    with pytest.raises(SystemExit, match="разбор не удался"):
        m.main(argv)
    assert list(tmp_path.rglob("*.bsl")) == []
