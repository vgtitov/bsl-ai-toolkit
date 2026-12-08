"""Тесты MCP чтения кода 1С (onec_mcp). Запуск:  uv run --with mcp --with pytest pytest -q
Создают временный «репозиторий» с модулем и проверяют discovery/search/find/read."""
import importlib
import os
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
from pathlib import Path

MCP_DIR = Path(__file__).resolve().parents[1] / "mcp"


def _make_src(tmp_path):
    # layout EDT: <repo>/src/<имя>/src/CommonModules/<Модуль>/Module.bsl
    mod = tmp_path / "myconf" / "src" / "ext" / "src" / "CommonModules" / "ТестМодуль"
    mod.mkdir(parents=True)
    (mod / "Module.bsl").write_text(
        "Функция ТестоваяФункция() Экспорт\n\tВозврат 1;\nКонецФункции\n", encoding="utf-8")
    return tmp_path


def _load(tmp_path, monkeypatch):
    monkeypatch.setenv("ONEC_SRC_DIR", str(tmp_path).replace("\\", "/"))
    sys.modules.pop("onec_mcp", None)               # переимпорт: discovery в момент импорта
    if str(MCP_DIR) not in sys.path:
        sys.path.insert(0, str(MCP_DIR))
    return importlib.import_module("onec_mcp")


def test_discovery_finds_root(tmp_path, monkeypatch):
    _make_src(tmp_path)
    m = _load(tmp_path, monkeypatch)
    assert m._ROOTS, "должен найти корень конфигурации по CommonModules"
    assert any("myconf" in r for r in m._ROOTS)


def test_search_returns_match_with_repo_tag(tmp_path, monkeypatch):
    _make_src(tmp_path)
    m = _load(tmp_path, monkeypatch)
    out = m.search_1c("ТестоваяФункция")
    assert "ТестоваяФункция" in out
    assert "[myconf]" in out, "слой должен быть помечен тегом репозитория"


def test_search_no_match(tmp_path, monkeypatch):
    _make_src(tmp_path)
    m = _load(tmp_path, monkeypatch)
    assert "ничего не найдено" in m.search_1c("ОтсутствующийТекстXYZ")


def test_find_object(tmp_path, monkeypatch):
    _make_src(tmp_path)
    m = _load(tmp_path, monkeypatch)
    out = m.find_object("ТестМодуль")
    assert "ТестМодуль" in out and "[myconf]" in out


def test_read_module(tmp_path, monkeypatch):
    _make_src(tmp_path)
    m = _load(tmp_path, monkeypatch)
    line = m.find_object("ТестМодуль").splitlines()[0]   # "[myconf] CommonModules/ТестМодуль"
    rel = line.split("] ", 1)[1] + "/Module.bsl"
    out = m.read_module(rel)
    assert "ТестоваяФункция" in out


def test_list_modules(tmp_path, monkeypatch):
    _make_src(tmp_path)
    m = _load(tmp_path, monkeypatch)
    assert "ТестМодуль" in m.list_modules()


def _external(root, name, kind, namespace="http://v8.1c.ru/8.3/MDClasses"):
    desc = root / f"{name}.xml"
    mod = root / name / "Ext" / "ObjectModule.bsl"
    mod.parent.mkdir(parents=True)
    mod.write_text("Процедура Пилот() Экспорт\n    ПилотМетка = 1;\nКонецПроцедуры\n", encoding="utf-8")
    desc.write_text(
        f'<MetaDataObject xmlns="{namespace}" version="2.20">'
        f'<{kind}><Properties><Name>{name}</Name></Properties></{kind}>'
        '</MetaDataObject>', encoding="utf-8")
    return desc, mod


def test_discovery_explicit_external_export(tmp_path, monkeypatch):
    root = tmp_path / "bundle with spaces"
    _make_src(root)
    extension = root / "extension" / "src" / "Extension" / "CommonModules"
    extension.mkdir(parents=True)
    (extension / "Module.bsl").write_text("ПримерРасширения", encoding="utf-8")
    _, epf_mod = _external(root, "ПилотОбработка", "ExternalDataProcessor")
    erf, erf_mod = _external(root, "ПилотОтчёт", "ExternalReport")
    (root / "unrelated.txt").write_text("ПилотМетка", encoding="utf-8")
    m = _load(root, monkeypatch)
    assert len(m._ROOTS) == 4
    assert "[myconf]" in m.search_1c("ТестоваяФункция")
    assert "[extension]" in m.search_1c("ПримерРасширения", "extension")
    matches = m.search_1c("ПилотМетка").splitlines()
    assert len(matches) == 2 and all("ObjectModule.bsl:2:" in line for line in matches)
    assert f"[ПилотОбработка] {epf_mod.parent.parent}.xml".replace(chr(92), "/") in m.find_object("ПилотОбработка")
    assert len(m.search_1c("ПилотМетка", "ПилотОтчёт").splitlines()) == 1
    report_descriptor = m.find_object("ПилотОтчёт").split("] ", 1)[1]
    assert Path(report_descriptor) == erf
    assert "ExternalReport" in m.read_module(report_descriptor)
    for match in matches:
        assert "ПилотМетка" in m.read_module(match.split(":2:", 1)[0], 2, 2)
    for mod in (epf_mod, erf_mod):
        assert "ПилотМетка" in m.read_module(str(mod), 2, 2)


def test_discovery_ignores_nested_and_invalid_external_lookalikes(tmp_path, monkeypatch):
    _external(tmp_path / "random-repo" / "src", "Nested", "ExternalReport")
    _external(tmp_path, "WrongNamespace", "ExternalReport", "urn:other")
    _external(tmp_path, "WrongKind", "Report")
    mismatch, _ = _external(tmp_path, "WrongName", "ExternalDataProcessor")
    mismatch.write_text(mismatch.read_text().replace("<Name>WrongName", "<Name>Other"))
    for invalid in ("", ".", ".."):
        (tmp_path / f"{invalid}.xml").write_text(mismatch.read_text().replace("Other", invalid))
    bad, _ = _external(tmp_path, "Broken", "ExternalReport")
    bad.write_text(bad.read_text()[:-3])
    m = _load(tmp_path, monkeypatch)
    assert not m._ROOTS


def test_external_inventory_honors_ignore(tmp_path, monkeypatch):
    _external(tmp_path, "Excluded", "ExternalReport")
    _external(tmp_path, "Allowed", "ExternalDataProcessor")
    monkeypatch.setenv("ONEC_SRC_IGNORE", "Excluded")
    m = _load(tmp_path, monkeypatch)
    assert m._ROOTS == [(tmp_path / "Allowed").as_posix()]


def test_exact_tag_keeps_fuzzy_unbracketed_scope(tmp_path, monkeypatch):
    _external(tmp_path, "Pilot", "ExternalDataProcessor")
    _external(tmp_path, "PilotReport", "ExternalReport")
    m = _load(tmp_path, monkeypatch)
    exact = m.search_1c("ПилотМетка", "[pilot]").splitlines()
    assert len(exact) == 1 and exact[0].startswith("[Pilot]/")
    assert len(m.search_1c("ПилотМетка", "pilot").splitlines()) == 2


def test_overlapping_cfe_keeps_only_legacy_scope(tmp_path, monkeypatch):
    _external(tmp_path, "Pilot", "ExternalDataProcessor")
    layer = tmp_path / "Pilot" / "src" / "Ext" / "CommonModules"
    layer.mkdir(parents=True)
    (layer / "Fixture.bsl").write_text("МаркерСлоя", encoding="utf-8")
    m = _load(tmp_path, monkeypatch)
    assert not m._EXTERNAL_ROOTS
    assert "МаркерСлоя" in m.search_1c("МаркерСлоя", "[Pilot]")


def test_duplicate_tags_require_unique_pin_labels(tmp_path, monkeypatch):
    _external(tmp_path, "Pilot", "ExternalReport")
    _make_src(tmp_path)
    config = tmp_path / "layers.toml"
    config.write_text('[[pin]]\npath = "myconf/src/ext/src"\nlabel = "pilot"\n')
    monkeypatch.setenv("ONEC_LAYERS_CONFIG", str(config))
    m = _load(tmp_path, monkeypatch)
    if m.tomllib is None:
        pytest.skip("requires TOML")
    for result in (m.search_1c("ПилотМетка", "[Pilot]"), m.find_object("Pilot", "[Pilot]"),
                   m.read_module("[Pilot]/Ext/ObjectModule.bsl"), m.list_modules("[Pilot]")):
        assert "неоднозначный тег" in result


def test_external_inventory_does_not_follow_links_or_relative_escape(tmp_path, monkeypatch):
    src = tmp_path / "exports"
    _, mod = _external(src, "Pilot", "ExternalReport")
    foreign = tmp_path / "HiddenModule.bsl"
    foreign.write_text("SecretSentinel", encoding="utf-8")
    try:
        (mod.parent / "Link.bsl").symlink_to(foreign)
        (mod.parent / "LinksFolder").symlink_to(tmp_path, target_is_directory=True)
        (src / "Alien.xml").symlink_to(src / "Pilot.xml")
        (src / "Alien").symlink_to(mod.parent.parent, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links not supported")
    m = _load(src, monkeypatch)
    assert m._ROOTS == [(src / "Pilot").as_posix()]
    for rg in (m.RG, None):
        monkeypatch.setattr(m, "RG", rg)
        assert "SecretSentinel" not in m.search_1c("Sentinel", "[Pilot]")
    assert "не найден" in m.find_object("Links", "[Pilot]")
    for path in ("[Pilot]/Ext/Link.bsl", "[Pilot]/../../HiddenModule.bsl", "Ext/Link.bsl"):
        assert "SecretSentinel" not in m.read_module(path)
    assert "SecretSentinel" in m.read_module(str(foreign))  # Existing direct absolute read.
    monkeypatch.chdir(tmp_path)
    assert "SecretSentinel" not in m.read_module("HiddenModule.bsl")  # Not an inventory path.



def test_external_physical_path_must_stay_inside_source(tmp_path, monkeypatch):
    src = tmp_path / "source"
    _, mod = _external(src, "Pilot", "ExternalReport")
    base = mod.parent.parent
    m = _load(src, monkeypatch)
    base_real = os.path.realpath(base)
    original = os.path.realpath

    def redirect(path):
        actual = original(path)
        if actual == base_real:
            return str(tmp_path / "other" / "Pilot")
        if actual == original(mod):
            return str(tmp_path / "other" / "ObjectModule.bsl")
        return actual

    with monkeypatch.context() as mock:
        mock.setattr(os.path, "realpath", redirect)
        assert not m._discover_external_roots()
        assert "ничего не найдено" in m.search_1c("ПилотМетка", "[Pilot]")
        assert "ПилотМетка" not in m.read_module("[Pilot]/Ext/ObjectModule.bsl")

    def only_module_redirect(path):
        actual = original(path)
        return str(tmp_path / "elsewhere" / mod.name) if actual == original(mod) else actual

    with monkeypatch.context() as mock:
        mock.setattr(os.path, "realpath", only_module_redirect)
        assert m._discover_external_roots()  # The root is valid; the individual file is not.
        assert "ничего не найдено" in m.search_1c("ПилотМетка", "[Pilot]")
        assert "ПилотМетка" not in m.read_module("[Pilot]/Ext/ObjectModule.bsl")


def test_reparse_attribute_rejected_even_without_islink(tmp_path, monkeypatch):
    m = _load(tmp_path, monkeypatch)
    with monkeypatch.context() as mock:
        mock.setattr(os, "lstat", lambda p: SimpleNamespace(
            st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT))
        assert not m._plain_entry(tmp_path, stat.S_ISDIR)


@pytest.mark.skipif(sys.platform != "win32", reason="requires NTFS directory junction support")
def test_windows_junction_never_creates_or_escapes_external_scope(tmp_path, monkeypatch):
    src, outside = tmp_path / "source", tmp_path / "outside"
    _, mod = _external(src, "Pilot", "ExternalReport")
    other_desc, other_mod = _external(outside, "Other", "ExternalReport")
    other_mod.write_text("OutsideNeedle", encoding="utf-8")
    (src / "Other.xml").write_bytes(other_desc.read_bytes())

    def junction(path, target):
        run = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(path), str(target)],
                             capture_output=True)
        if run.returncode:
            pytest.skip(f"mklink /J returned {run.returncode}")

    junction(src / "Other", other_mod.parent.parent)
    junction(mod.parent / "Junction", other_mod.parent)
    m = _load(src, monkeypatch)
    assert m._ROOTS == [(src / "Pilot").as_posix()]
    assert "OutsideNeedle" not in m.search_1c("Outside", "[Pilot]")
    assert "не найден" in m.find_object("Junction", "[Pilot]")
    assert "OutsideNeedle" not in m.read_module("[Pilot]/Ext/Junction/ObjectModule.bsl")


def test_external_search_skips_hidden_and_special_before_open(tmp_path, monkeypatch):
    _, mod = _external(tmp_path, "Pilot", "ExternalReport")
    hidden_dir = mod.parent / ".git"
    hidden_dir.mkdir()
    hidden_inside = hidden_dir / "config"
    hidden_inside.write_text("HiddenNeedle", encoding="utf-8")
    hidden_leaf = mod.parent / ".hidden.bsl"
    hidden_leaf.write_text("HiddenNeedle", encoding="utf-8")
    forbidden = {hidden_inside.name, hidden_leaf.name}
    if hasattr(os, "mkfifo"):
        fifo = mod.parent / "blocked.fifo"
        os.mkfifo(fifo)
        forbidden.add(fifo.name)

    m = _load(tmp_path, monkeypatch)
    import builtins
    original = builtins.open
    attempts = []

    def spy(path, *args, **kwargs):
        if Path(path).name in forbidden:
            attempts.append(path)
            raise OSError("the search must not attempt this open")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as mock:
        mock.setattr(builtins, "open", spy)
        assert "ничего не найдено" in m.search_1c("HiddenNeedle", "[Pilot]")
        assert not attempts
    assert "не найден" in m.find_object(".git", "[Pilot]")
    assert "HiddenNeedle" not in m.read_module("[Pilot]/Ext/.hidden.bsl")
    assert "HiddenNeedle" in m.read_module(str(hidden_leaf))  # Existing explicit absolute read.
