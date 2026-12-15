"""Тесты ib_registry — `--base <имя>` по реестру баз (designer_sync, onec_verify):
что считается именем, поиск реестра, подстановка conn/--host/--contour, отказ записи в writable=false.
Запуск:  python -m pytest -q tests/test_ib_registry.py
"""
import argparse
import importlib
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
REGISTRY = """
[bases]
SHOP_ERP      = { conn = "app-01\\\\Shop_ERP", env = "prod", writable = false, ssh_host = "hub-01", terminal = "hub-01" }
SHOP_ERP_TEST = { conn = "test-01\\\\Shop_ERP_Test", env = "test", writable = true, ssh_host = "hub-01" }
SHOP_BRANCH_ERP   = { conn = "branch-app\\\\Shop_Branch_ERP", env = "prod", writable = false, ssh_host = "", terminal = "branch-rdp" }
"""


def _load():
    sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.reload(importlib.import_module("ib_registry"))


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "bases.org.toml").write_text(REGISTRY, encoding="utf-8")
    (tmp_path / "config" / "bases.example.toml").write_text("[bases]\n", encoding="utf-8")
    sub = tmp_path / "work" / "task"
    sub.mkdir(parents=True)
    return tmp_path, sub


def _args(base, host=None, contour=None, allow=False):
    return argparse.Namespace(base=base, host=host, contour=contour, allow_readonly_base=allow)


def test_is_registry_name(tmp_path):
    m = _load()
    assert m.is_registry_name("Shop_ERP_Test")
    assert not m.is_registry_name("app-01\\Shop_ERP")          # уже сервер\база
    assert not m.is_registry_name("C:\\bases\\dev")             # путь Windows
    assert not m.is_registry_name("/srv/bases/dev")
    assert not m.is_registry_name(str(tmp_path))                # существующий каталог — файловая база
    assert not m.is_registry_name("")


def test_registry_found_upwards_skipping_example(repo):
    m = _load()
    root, sub = repo
    assert m.find_registry(env={}, start=sub) == root / "config" / "bases.org.toml"


def test_env_registry_wins_and_must_exist(repo, tmp_path):
    m = _load()
    root, sub = repo
    p = root / "config" / "bases.org.toml"
    assert m.find_registry(env={"ONEC_BASES_REGISTRY": str(p)}, start=Path("/")) == p
    with pytest.raises(SystemExit):
        m.find_registry(env={"ONEC_BASES_REGISTRY": str(tmp_path / "nope.toml")})


def test_two_registries_are_ambiguous(repo):
    m = _load()
    root, sub = repo
    (root / "config" / "bases.other.toml").write_text("[bases]\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="несколько реестров"):
        m.find_registry(env={}, start=sub)


def test_resolve_fills_conn_host_contour(repo):
    m = _load()
    root, sub = repo
    a = _args("shop_erp_test")                                   # регистр не важен
    m.resolve_base_args(a, writes=True, env={}, start=sub)
    assert (a.base, a.host, a.contour) == ("test-01\\Shop_ERP_Test", "hub-01", "SHOP_ERP_TEST")


def test_explicit_args_beat_registry(repo):
    m = _load()
    root, sub = repo
    a = _args("Shop_ERP_Test", host="local", contour="MYKEY")
    m.resolve_base_args(a, writes=False, env={}, start=sub)
    assert (a.base, a.host, a.contour) == ("test-01\\Shop_ERP_Test", "local", "MYKEY")


def test_server_base_untouched(repo):
    m = _load()
    root, sub = repo
    a = _args("app-01\\Shop_ERP")
    m.resolve_base_args(a, writes=True, env={}, start=sub)      # записи по явной строке не мешаем
    assert (a.base, a.host, a.contour) == ("app-01\\Shop_ERP", None, None)


def test_readonly_base_refuses_execute(repo):
    m = _load()
    root, sub = repo
    with pytest.raises(SystemExit, match="writable=true"):
        m.resolve_base_args(_args("Shop_ERP"), writes=True, env={}, start=sub)
    m.resolve_base_args(_args("Shop_ERP"), writes=False, env={}, start=sub)          # чтение — можно
    a = _args("Shop_ERP", allow=True)
    with pytest.raises(SystemExit, match="writable=true"):
        m.resolve_base_args(a, writes=True, env={}, start=sub)


def test_no_ssh_host_is_explained(repo):
    m = _load()
    root, sub = repo
    with pytest.raises(SystemExit, match="branch-rdp"):
        m.resolve_base_args(_args("Shop_Branch_ERP"), writes=False, env={}, start=sub)
    a = _args("Shop_Branch_ERP", host="local")                        # рядом с кластером — явно
    m.resolve_base_args(a, writes=False, env={}, start=sub)
    assert a.host == "local"


def test_unknown_name_suggests(repo):
    m = _load()
    root, sub = repo
    with pytest.raises(SystemExit, match="SHOP_ERP"):
        m.resolve_base_args(_args("Shop_ERP_Tst"), writes=False, env={}, start=sub)


def test_designer_sync_deploy_requires_host_without_registry(repo, monkeypatch):
    sys.path.insert(0, str(SCRIPTS_DIR))
    ds = importlib.reload(importlib.import_module("designer_sync"))
    root, sub = repo
    monkeypatch.chdir(sub)
    with pytest.raises(SystemExit):
        ds.main(["deploy-extension", "--base", "app-01\\Shop_ERP", "--ext", "X", "--src", str(sub)])


def test_designer_sync_load_refuses_prod_by_name(repo, monkeypatch):
    sys.path.insert(0, str(SCRIPTS_DIR))
    ds = importlib.reload(importlib.import_module("designer_sync"))
    root, sub = repo
    monkeypatch.chdir(sub)
    monkeypatch.delenv("ONEC_BASES_REGISTRY", raising=False)
    with pytest.raises(SystemExit, match="writable=true"):
        ds.main(["load", "--base", "Shop_ERP", "--files", "x.xml"])


def test_same_base_name_on_two_servers(tmp_path):
    m = _load()
    reg = tmp_path / "bases.t.toml"
    reg.write_text('[bases]\n'
                   'ERP_TEST = { conn = "test-server\\\\ERP", writable = true, ssh_host = "t" }\n'
                   'ERP = { conn = "prod-server\\\\ERP", writable = false, ssh_host = "p" }\n'
                   'COPY_A = { conn = "a\\\\Twin", ssh_host = "a" }\n'
                   'COPY_B = { conn = "b\\\\Twin", ssh_host = "b" }\n', encoding="utf-8")
    assert m.lookup("erp", reg)[0] == "ERP"                 # точный ключ сильнее имени из conn
    with pytest.raises(SystemExit, match="неоднозначно"):
        m.lookup("twin", reg)

def test_missing_writable_refuses_execution(repo):
    m = _load()
    root, sub = repo
    reg = root / "config" / "bases.synthetic.toml"
    reg.write_text('[bases]\nSHOP = { conn = "app\\\\Shop", ssh_host = "rds" }\n', encoding="utf-8")
    a = _args("SHOP")
    with pytest.raises(SystemExit, match="writable=true"):
        m.resolve_base_args(a, writes=True, env={"ONEC_BASES_REGISTRY": str(reg)})
    assert a.base == "SHOP"


def test_smoke_refuses_readonly_before_transport(repo, monkeypatch):
    sys.path.insert(0, str(SCRIPTS_DIR))
    mod = importlib.reload(importlib.import_module("onec_verify"))
    root, sub = repo
    monkeypatch.chdir(sub)
    monkeypatch.delenv("ONEC_BASES_REGISTRY", raising=False)
    monkeypatch.setattr(mod, "resolve_bin", lambda x: pytest.fail("unexpected native transport"))
    with pytest.raises(SystemExit, match="writable=true"):
        mod.main(["smoke", "--base", "Shop_ERP", "--scenario", "unused.json"])
