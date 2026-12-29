"""Тесты designer_sync — точечный цикл dump/load пакетным Конфигуратором:
резолв учёток по контурам (логин един, пароль с суффиксом), файловая vs серверная база,
сборка командной строки (listFile = дот-нотация объектов, -files = пути), список
изменённых файлов по git-статусу каталога выгрузки.
Запуск:  python -m pytest -q tests/test_designer_sync.py
"""
import importlib
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


def _load():
    sys.path.insert(0, str(SCRIPTS_DIR))
    return importlib.reload(importlib.import_module("designer_sync"))


def test_resolve_cred_contour_and_fallback():
    m = _load()
    env = {"ONEC_IB_USER": "ivanov", "ONEC_IB_PASS": "common", "ONEC_IB_PASS_KZ": "kzpass"}
    assert m.resolve_cred("IB", "kz", env) == ("ivanov", "kzpass")     # пароль контура
    assert m.resolve_cred("IB", "rb", env) == ("ivanov", "common")     # фолбэк без суффикса
    assert m.resolve_cred("IB", None, env) == ("ivanov", "common")
    assert m.resolve_cred("STORAGE", "kz", {}) == (None, None)         # не задано — без /N /P


def test_resolve_cred_priority_storage_name_over_contour():
    # пароли бывают разные ПО ХРАНИЛИЩАМ одного контура: первый найденный из списка ключей
    m = _load()
    env = {"ONEC_STORAGE_USER": "u", "ONEC_STORAGE_PASS": "base",
           "ONEC_STORAGE_PASS_RB": "rb", "ONEC_STORAGE_PASS_ERP_RB_PROD": "erp-rb"}
    assert m.resolve_cred("STORAGE", ["ERP_RB_PROD", "RB"], env) == ("u", "erp-rb")  # имя хранилища первично
    assert m.resolve_cred("STORAGE", ["UT_RB_PROD", "RB"], env) == ("u", "rb")       # нет имени → контур
    assert m.resolve_cred("STORAGE", ["ERP_KZ_PROD", "KZ"], env) == ("u", "base")    # нет обоих → общий


def test_base_args_file_vs_server(tmp_path):
    m = _load()
    assert m.base_args(str(tmp_path)) == ["/F", str(tmp_path)]         # каталог существует → файловая
    assert m.base_args(r"srv-1c\ERP_KZ_Dev") == ["/S", r"srv-1c\ERP_KZ_Dev"]  # иначе сервер\база


def test_build_dump_cmd_objects_listfile_and_extension(tmp_path):
    m = _load()
    cmd, listfile = m.build_dump_cmd(
        v8="1cv8", base=str(tmp_path), out_dir=str(tmp_path / "out"),
        objects=["ОбщийМодуль.Тест", "Справочник.Товары"],
        user="u", password="p", extension="Расширение", log=str(tmp_path / "o.log"))
    text = Path(listfile).read_text(encoding="utf-8-sig")
    assert text.splitlines() == ["ОбщийМодуль.Тест", "Справочник.Товары"]
    assert cmd[:2] == ["1cv8", "DESIGNER"]
    for part in ("/DumpConfigToFiles", "-listFile", "-Extension", "Расширение",
                 "/N", "u", "/P", "p", "/DisableStartupDialogs"):
        assert part in cmd
    # без objects — полная выгрузка, listFile не пишется
    cmd2, lf2 = m.build_dump_cmd(v8="1cv8", base=str(tmp_path), out_dir=str(tmp_path / "out"),
                                 objects=None, user=None, password=None, extension=None,
                                 log=str(tmp_path / "o.log"))
    assert lf2 is None and "-listFile" not in cmd2 and "/N" not in cmd2


def test_build_load_cmd_files_normalized(tmp_path):
    m = _load()
    cmd = m.build_load_cmd(
        v8="1cv8", base=str(tmp_path), src_dir=str(tmp_path / "out"),
        files=[r"CommonModules\Тест\Ext\Module.bsl", "Configuration.xml"],
        user=None, password=None, extension=None, log=str(tmp_path / "o.log"))
    i = cmd.index("-files")
    assert cmd[i + 1] == "CommonModules/Тест/Ext/Module.bsl,Configuration.xml"  # слэши и запятая
    assert "/LoadConfigFromFiles" in cmd and "/N" not in cmd


class _FakeRunner:
    """Двойник Runner — без реального SSH/scp, только запись вызовов."""
    def __init__(self):
        self.host = "term-01"
        self.made_dirs = []
        self.run_calls = []

    def makedirs(self, path, timeout=60):
        self.made_dirs.append(path)

    def run(self, cmd, timeout=600):
        self.run_calls.append(cmd)
        return 0, "__DSGN_OK__"

    def put(self, local, remote, timeout=300):
        pass

    def remove(self, path, timeout=60):
        pass


def test_remote_dump_uses_runner_and_fetches_result(monkeypatch, tmp_path):
    """--host: точечная выгрузка идёт через Runner (не локальный subprocess), а итог
    возвращается локально через fetch_tree — иначе результата на диске не окажется."""
    m = _load()
    r = _FakeRunner()
    calls = {}

    def fake_dump_extension(runner, base, user, pwd, ext, remote_dst, log=None, objects=None):
        calls["dump"] = (runner, base, ext, remote_dst, objects)

    def fake_fetch_tree(runner, remote_dir, local_dir):
        calls["fetch"] = (runner, remote_dir, local_dir)

    monkeypatch.setattr("onec_metadata.apply.dumpload.dump_extension", fake_dump_extension)
    monkeypatch.setattr("onec_metadata.apply.dumpload.fetch_tree", fake_fetch_tree)

    out_dir = tmp_path / "out"
    m.remote_dump(r, r"srv-1c\ERP_Test", "u", "p", "Расширение",
                 ["ОбщийМодуль.Тест"], str(out_dir), workdir=r"C:\work\point_sync")

    assert r.made_dirs == [r"C:\work\point_sync"]
    dump_runner, dump_base, dump_ext, remote_dst, objects = calls["dump"]
    assert dump_runner is r
    assert dump_base == r"srv-1c\ERP_Test"
    assert dump_ext == "Расширение"
    assert objects == ["ОбщийМодуль.Тест"]
    fetch_runner, fetch_remote_dir, fetch_local_dir = calls["fetch"]
    assert fetch_runner is r
    assert fetch_remote_dir == remote_dst          # тот же удалённый каталог, что дампили
    assert fetch_local_dir == out_dir.resolve()


def test_remote_load_uploads_then_loads_without_update_dbcfg(monkeypatch, tmp_path):
    """--host: точечная загрузка сперва отправляет локальный каталог на сервер (иначе
    файлов, которые правил AI локально, там просто нет), затем -files; UpdateDBCfg
    в ad hoc цикле НЕ вызывается — это шаг человека в Конфигураторе."""
    m = _load()
    r = _FakeRunner()
    calls = {}

    def fake_upload(runner, local_dir, remote_dir):
        calls["upload"] = (runner, local_dir, remote_dir)

    def fake_load_extension(runner, base, user, pwd, ext, remote_src, log=None,
                            files=None, update_dbcfg=True):
        calls["load"] = (runner, base, ext, remote_src, files, update_dbcfg)

    monkeypatch.setattr(m, "_upload_dir_plain", fake_upload)
    monkeypatch.setattr("onec_metadata.apply.dumpload.load_extension", fake_load_extension)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    m.remote_load(r, r"srv-1c\ERP_Test", "u", "p", "Расширение",
                 [r"CommonModules\X\Ext\Module.bsl"], str(out_dir), workdir=r"C:\work\point_sync")

    assert r.made_dirs == [r"C:\work\point_sync"]
    up_runner, up_local, up_remote = calls["upload"]
    assert up_runner is r
    assert up_local == out_dir.resolve()
    load_runner, load_base, load_ext, remote_src, files, update_dbcfg = calls["load"]
    assert load_runner is r
    assert remote_src == up_remote                 # грузим ровно то, что залили
    assert files == [r"CommonModules\X\Ext\Module.bsl"]
    assert update_dbcfg is False


def test_remote_deploy_extension_uploads_then_loads_with_update_dbcfg(monkeypatch, tmp_path):
    """--host: деплой ЦЕЛОГО расширения (не точечных объектов) — сперва весь src/
    уходит на сервер (иначе LoadConfigFromFiles там нечего читать), потом
    LoadConfigFromFiles + ОБЯЗАТЕЛЬНО UpdateDBCfg (в отличие от remote_load точечного
    цикла — здесь это полный цикл применения расширения, не ad hoc правка)."""
    m = _load()
    r = _FakeRunner()
    calls = {}

    def fake_upload(runner, local_dir, remote_dir):
        calls["upload"] = (runner, local_dir, remote_dir)

    def fake_load_extension(runner, base, user, pwd, ext, remote_src, log=None,
                            files=None, update_dbcfg=True):
        calls["load"] = (runner, base, ext, remote_src, update_dbcfg)

    monkeypatch.setattr(m, "_upload_dir_plain", fake_upload)
    monkeypatch.setattr("onec_metadata.apply.dumpload.load_extension", fake_load_extension)

    src_dir = tmp_path / "ai_debug_src"
    src_dir.mkdir()
    m.remote_deploy_extension(r, r"srv-1c\ERP_Test", "u", "p",
                              "ai_debug", str(src_dir), workdir=r"C:\work\ext_deploy")

    assert r.made_dirs == [r"C:\work\ext_deploy"]
    up_runner, up_local, up_remote = calls["upload"]
    assert up_runner is r
    assert up_local == src_dir.resolve()
    load_runner, load_base, load_ext, remote_src, update_dbcfg = calls["load"]
    assert load_runner is r
    assert load_ext == "ai_debug"
    assert remote_src == up_remote
    assert update_dbcfg is True


def test_changed_files_via_git(tmp_path):
    m = _load()
    d = tmp_path / "out"
    (d / "CommonModules").mkdir(parents=True)
    keep = d / "CommonModules" / "A.bsl"
    keep.write_text("х", encoding="utf-8")
    run = lambda *a: subprocess.run(["git", "-C", str(d), *a], capture_output=True, check=True)
    run("init"); run("add", "-A")
    run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "base")
    keep.write_text("правка", encoding="utf-8")                    # изменённый
    (d / "CommonModules" / "B.bsl").write_text("новый", encoding="utf-8")  # новый
    got = m.changed_files(str(d))
    assert sorted(got) == ["CommonModules/A.bsl", "CommonModules/B.bsl"]
    assert m.changed_files(str(tmp_path)) is None                  # нет git — None, не падение


def test_resolve_cred_user_per_key():
    # dev-базы со своим логином: логин по ключу первичен, общий — фолбэк
    m = _load()
    env = {"ONEC_IB_USER": "common", "ONEC_IB_USER_AZ_DEV": "Иванов И", "ONEC_IB_PASS_AZ_DEV": "p"}
    assert m.resolve_cred("IB", "az_dev", env) == ("Иванов И", "p")
    assert m.resolve_cred("IB", "kz", env) == ("common", None)


class _LogRunner(_FakeRunner):
    def __init__(self):
        super().__init__()
        self.puts = {}

    def read_text(self, path, timeout=60):
        return ""


def test_repo_lock_puts_objects_file_and_masks_nothing_in_order(monkeypatch):
    m = _load()
    r = _LogRunner()
    put = {}
    monkeypatch.setattr("onec_metadata.apply.dumpload._put_text",
                        lambda runner, path, text: put.update({path: text}))
    m.run_repo(r, r"srv\Base", "u", "p", (r"C:\Repo Store\erp", "Иванов И", "rp"), "lock",
               objects=["ОбщийМодуль.askСервер"], workdir=r"C:\w")
    (path, xml), = put.items()
    assert path.startswith(r"C:\w\repo_objects_") and path.endswith(".xml")
    assert 'fullName="ОбщийМодуль.askСервер"' in xml and 'includeChildObjects="false"' in xml
    cmd = r.run_calls[0]
    # соединение с хранилищем — до действия, путь и логин с пробелом — в кавычках
    assert cmd.index(r'/ConfigurationRepositoryF "C:\Repo Store\erp"') < cmd.index("/ConfigurationRepositoryLock")
    assert '/ConfigurationRepositoryN "Иванов И"' in cmd
    assert f"-Objects {path} -revised" in cmd


def test_repo_commit_requires_objects_and_comment():
    m = _load()
    import pytest
    with pytest.raises(SystemExit):
        m.run_repo(_LogRunner(), "b", "u", "p", ("r", "u", "p"), "commit", objects=["X.Y"], workdir="w")
    with pytest.raises(SystemExit):
        m.run_repo(_LogRunner(), "b", "u", "p", ("r", "u", "p"), "lock", workdir="w")


def test_updatedb_action_last_before_out():
    m = _load()
    r = _LogRunner()
    m.update_db(r, r"srv\Base", "u", "p", "Ext", workdir=r"C:\w")
    cmd = r.run_calls[0]
    assert cmd.index("/UpdateDBCfg -Extension Ext") > cmd.index("/DisableStartupMessages")
    assert cmd.index("/UpdateDBCfg") < cmd.index("/Out") and "chcp" not in cmd


def test_mask_password_all_forms():
    sys.path.insert(0, str(SCRIPTS_DIR.parent))
    from onec_metadata.apply.runner import mask_password
    s = 'x /P"a b" /N"u" /ConfigurationRepositoryP rp2 /P sec3 /Psec4'
    out = mask_password(s)
    for secret in ("a b", "rp2", "sec3", "sec4"):
        assert secret not in out


def test_resolve_cred_pair_from_one_key():
    # логин KEY1 не склеивается с паролем KEY2
    m = _load()
    env = {"ONEC_IB_USER_A": "ua", "ONEC_IB_PASS_B": "pb", "ONEC_IB_PASS": "pc"}
    assert m.resolve_cred("IB", ["A", "B"], env) == ("ua", "pc")


def test_password_with_space_is_one_arg_and_fully_masked():
    sys.path.insert(0, str(SCRIPTS_DIR.parent))
    from onec_metadata.apply.runner import designer_cmd, mask_password
    m = _load()
    cmd = designer_cmd(r"srv\b", "u", "ab cd", "/X", [], "l.log")
    assert '/P"ab cd"' in cmd
    conn = m.repo_conn("r", "u", "ef gh")
    assert '/ConfigurationRepositoryP "ef gh"' in conn
    out = mask_password(cmd + " " + conn)
    assert "ab" not in out.replace("/DisableStartup", "") and "cd" not in out and "ef" not in out and "gh" not in out


def test_repo_update_objects_and_force_explicit():
    m = _load()
    assert m.repo_action("update") == ("/ConfigurationRepositoryUpdateCfg", [])
    assert m.repo_action("update", objects_file="f.xml", force=True) == \
        ("/ConfigurationRepositoryUpdateCfg", ["-Objects", "f.xml", "-force"])


def test_repo_update_to_version(monkeypatch, capsys):
    import pytest
    m = _load()
    assert m.repo_action("update", ext="Ext", force=True, version=6) == \
        ("/ConfigurationRepositoryUpdateCfg", ["-v", "6", "-force", "-Extension", "Ext"])
    for key, value in {"ONEC_IB_USER": "u", "ONEC_IB_PASS": "p", "ONEC_REPO_PATH": "r",
                       "ONEC_REPO_USER": "ru", "ONEC_REPO_PASS": "rp"}.items():
        monkeypatch.setenv(key, value)
    seen = {}
    monkeypatch.setattr(m, "run_repo", lambda *a, **kw: seen.update(kw, op=a[5]))
    m.main(["repo", "update", "--base", r"srv\Base", "--version", "6"])
    assert seen == {"op": "update", "version": 6}
    assert "не подключённая к хранилищу" in capsys.readouterr().err     # успех платформы здесь не доказательство
    # молча проигнорированная версия опаснее отказа: человек решит, что смотрит на старый код
    for argv in (["lock", "--objects", "X.Y", "--version", "6"], ["history", "--version", "6"], ["update", "--version", "0"]):
        with pytest.raises(SystemExit, match="только для repo update"):
            m.main(["repo", *argv, "--base", r"srv\Base"])


def test_unsafe_chars_rejected_before_command_is_built():
    """Пароль ab"cd ef маска закрыла бы не целиком: отказ на входе, пока Runner собирает строку."""
    import pytest
    from onec_metadata.apply.runner import designer_cmd, pass_arg, quote_arg
    m = _load()
    for ch in ['"', "&", "|", "<", ">", "^", "%", "\n", "\r"]:
        with pytest.raises(ValueError):
            pass_arg(f"ab{ch}cd ef")
        with pytest.raises(ValueError):
            quote_arg(f"DEV-1{ch}x")                      # --comment
        with pytest.raises(ValueError):
            m.repo_conn(r"C:\R", "u", f"p{ch}")
        with pytest.raises(ValueError):
            designer_cmd(r"srv\B", f"u{ch}", "p", "/UpdateDBCfg", [], "l")
    assert quote_arg(r'"C:\Program Files\x"') == r'"C:\Program Files\x"'


def test_empty_password_is_a_password_not_missing():
    m = _load()
    from onec_metadata.apply.runner import mask_password, pass_arg
    assert m.resolve_cred("IB", "dev", {"ONEC_IB_USER": "u", "ONEC_IB_PASS": "x",
                                        "ONEC_IB_PASS_DEV": ""}) == ("u", "")
    assert m.resolve_cred("IB", "dev", {"ONEC_IB_USER": "u"}) == ("u", None)
    assert pass_arg("") == '/P""'
    assert mask_password('1cv8 /P"" /DisableStartupDialogs') == "1cv8 /P*** /DisableStartupDialogs"


def test_repo_objects_file_unique_per_call(monkeypatch):
    m = _load()
    put = {}
    monkeypatch.setattr("onec_metadata.apply.dumpload._put_text",
                        lambda runner, path, text: put.update({path: text}))
    logs = set()
    for _ in range(2):
        r = _LogRunner()
        m.run_repo(r, r"srv\B", "u", "p", (r"C:\R", "ru", "rp"), "lock",
                   objects=["ОбщийМодуль.X"], workdir=r"C:\w")
        logs.add(r.run_calls[0].rsplit("/Out ", 1)[1].split()[0])
    assert len(put) == 2 and len(logs) == 2          # и список объектов, и журнал — свои на вызов


def test_base_and_tab_are_rejected_like_other_command_parts():
    import pytest
    from onec_metadata.apply.runner import conn_arg, designer_cmd, pass_arg
    with pytest.raises(ValueError):
        conn_arg('srv\\Base" & calc & rem "')
    with pytest.raises(ValueError):
        designer_cmd('srv\\B&x', "u", "p", "/UpdateDBCfg", [], "l")
    with pytest.raises(ValueError):
        pass_arg("ab\tcd")
    assert conn_arg(r"srv\Base") == r"/S srv\Base"
    assert conn_arg(r'/F"C:\Bases\x"') == r'/F"C:\Bases\x"'


def test_base_quotes_and_edge_tabs_cannot_smuggle_options():
    import pytest
    from onec_metadata.apply.runner import conn_arg
    for bad in ['srv\\Base" /Nbad "', '\tsrv\\Base', 'srv\\Base\t', 'File="C:\\x" /Nbad', '/F"C:\\x" /Nbad "y"']:
        with pytest.raises(ValueError):
            conn_arg(bad)
    assert conn_arg('/IBConnectionString"File=C:\\b;"') == '/IBConnectionString"File=C:\\b;"'


def test_quoted_path_with_ampersand_stays_valid():
    from onec_metadata.apply.runner import conn_arg
    assert conn_arg(r'/F"C:\Bases\R&D\base"') == r'/F"C:\Bases\R&D\base"'


def test_ready_flag_must_be_a_single_argument():
    import pytest
    from onec_metadata.apply.runner import conn_arg
    for bad in ['/F /Nbad /Pxx "y"', '/S srv\\B /Nbad', '/IBConnectionString /Nbad "File=x;"']:
        with pytest.raises(ValueError):
            conn_arg(bad)
    assert conn_arg(r"/S srv\Base") == r"/S srv\Base"


def test_flag_case_quoted_file_and_plain_name_with_option():
    import pytest
    from onec_metadata.apply.runner import conn_arg
    for bad in [r"/s srv\Base /Nbad", r"srv\Base /Nbad", '/f /Nbad "y"']:
        with pytest.raises(ValueError):
            conn_arg(bad)
    assert conn_arg('File="C:\\Bases\\Main";') == '/F"C:\\Bases\\Main"'
    assert conn_arg(r"C:\Program Files\base") == '/F"C:\\Program Files\\base"'


def test_quoted_server_flag_and_file_case():
    from onec_metadata.apply.runner import conn_arg
    assert conn_arg('/S"srv\\Main"') == '/S"srv\\Main"'
    assert conn_arg('FILE=C:\\Bases\\Main;') == '/F"C:\\Bases\\Main"'
    assert conn_arg('file="C:\\Bases\\Main";') == '/F"C:\\Bases\\Main"'


def _report(*versions):
    """Отчёт хранилища во внутреннем формате табличного документа: ячейки {"#","…"}."""
    cells = ["Отчет по версиям хранилища"]
    for ver, user, date, time, comment, objects in versions:
        cells += ["Версия:", str(ver), "Пользователь:", user, "Дата создания:", date,
                  "Время создания:", time, "Комментарий:", comment]
        for kind, names in objects.items():
            cells += [kind] + names
    return "{" + ",".join('{"#","%s"}' % c.replace('"', '""') for c in cells) + "}"


def test_parse_repo_report_versions_and_objects():
    m = _load()
    text = _report((7, "Автор А", "30.11.2026", "9:05:01", 'DEMO-1 "кавычки"',
                    {"Изменены:": ["ОбщийМодуль.А"], "Удалены:": ["Справочник.Б"]}))
    [v] = m.parse_repo_report(text)
    assert (v["ver"], v["user"], v["comment"]) == (7, "Автор А", 'DEMO-1 "кавычки"')
    assert v["objects"] == [("~", "ОбщийМодуль.А"), ("-", "Справочник.Б")]
    assert m._version_dt(v).hour == 9


def test_check_versions_findings():
    m = _load()
    vs = m.parse_repo_report(_report(
        (1, "Автор Г", "20.11.2026", "10:00:00", "", {"Добавлены:": [f"О.{i}" for i in range(150)]}),
        (2, "Автор А", "21.11.2026", "10:00:00", "DEMO-1", {"Изменены:": ["ОбщийМодуль.А"]}),
        (3, "Автор А", "21.11.2026", "11:00:00", "DEMO-1 доп", {"Изменены:": ["ОбщийМодуль.А"]}),
        (4, "Автор Б", "22.11.2026", "10:00:00", "без номера", {"Изменены:": ["ОбщийМодуль.Б"]}),
        (5, "Автор Б", "22.11.2026", "11:00:00", "DEMO-2", {"Изменены:": ["ОбщийМодуль.Б"],
                                                          "Удалены:": ["Справочник.В"]}),
        (6, "Автор В", "23.11.2026", "10:00:00", "DEMO-3", {"Изменены:": ["ОбщийМодуль.Б"]}),
    ))
    got = m.check_versions(vs, approved=["DEMO-1", "DEMO-3", "DEMO-9"])
    f = "\n".join(got["findings"])
    assert "v1 (Автор Г): пустой комментарий" in f
    assert "массовая версия, объектов 150" in f and "О.1:" not in f      # v1 не пересекается со всеми
    assert "v4 (Автор Б): в комментарии нет номера задачи" in f
    assert "удалены объекты: Справочник.В" in f
    assert "ОбщийМодуль.Б: разные авторы в 3 версиях" in f
    assert "ОбщийМодуль.А" not in f                                       # один автор подряд — норма
    assert "DEMO-2: помещено (v5), но нет в одобренном списке" in f
    assert "DEMO-9: в одобренном списке, но в хранилище за период версий нет" in f
    assert got["tickets"]["DEMO-1"] == [2, 3]
    md = m.history_markdown(vs, got, "Демо")
    assert "| DEMO-1 | v2, v3 | Автор А |" in md and "### v6 — Автор В" in md
    assert "Новых версий нет" in m.history_markdown([], {"tickets": {}, "findings": []}, "Демо")


def test_repo_marks_roundtrip(tmp_path, monkeypatch):
    m = _load()
    monkeypatch.setenv("ONEC_REPO_MARKS", str(tmp_path / "marks.json"))
    assert m.read_mark(r"srv\Base") is None
    m.save_mark(r"srv\Base", None, 12)
    m.save_mark(r"srv\Base", "Ext", 5)
    assert (m.read_mark(r"srv\Base"), m.read_mark(r"srv\Base", "Ext")) == (12, 5)


def test_repo_history_rejects_unrecognized_report_after_mark(tmp_path, monkeypatch):
    import pytest
    from types import SimpleNamespace

    m = _load()
    monkeypatch.setenv("ONEC_REPO_MARKS", str(tmp_path / "marks.json"))
    m.save_mark("Base", None, 12)
    monkeypatch.setattr(m, "repo_report", lambda *_: '{"#","Repository version report"}')
    args = SimpleNamespace(base="Base", ext=None, from_version=None, since=None, approved=None,
                           ticket_re=r"[A-Z]+-\d+", mark=True, md=None)
    with pytest.raises(SystemExit, match="не распознаны"):
        m._repo_history(args, None, "u", "p", ("path", "ru", "rp"))
    assert m.read_mark("Base") == 12


def test_repo_marks_do_not_move_backwards(tmp_path, monkeypatch):
    m = _load()
    monkeypatch.setenv("ONEC_REPO_MARKS", str(tmp_path / "marks.json"))
    m.save_mark("Base", None, 12)
    m.save_mark("Base", None, 10)
    assert m.read_mark("Base") == 12


def test_designer_failure_does_not_leak_repo_password():
    # ApplyError печатался с action целиком: /ConfigurationRepositoryP "<пароль>" уходил в чат открытым
    import pytest
    _load()
    from onec_metadata.apply import dumpload

    class FailRunner:
        shell = True
        def run(self, cmd, timeout=0):
            return 1, cmd + "\n__DSGN_FAIL__"
        def read_text(self, path, timeout=0):
            return 'Пользователь ИБ не идентифицирован: /ConfigurationRepositoryP "S3cret-pw"'

    action = '/ConfigurationRepositoryF tcp://h/R /ConfigurationRepositoryN "u" /ConfigurationRepositoryP "S3cret-pw" /ConfigurationRepositoryReport'
    with pytest.raises(dumpload.ApplyError) as e:
        dumpload._run_designer(FailRunner(), r"srv\Base", "user", "ib-pw", action, [], r"C:\w\log.txt")
    assert "S3cret-pw" not in str(e.value) and "ib-pw" not in str(e.value)


def test_designer_no_license_is_failure_despite_exit_0():
    # 1cv8 на файловой базе без лицензии отвечает кодом 0 — ложный успех ломал history («новых версий нет»)
    import pytest
    _load()
    from onec_metadata.apply import dumpload

    class NoLicense:
        shell = True
        def run(self, cmd, timeout=0):
            return 0, "__DSGN_OK__"
        def read_text(self, path, timeout=0):
            return "Не найдена лицензия. Не обнаружен ключ защиты программы"

    with pytest.raises(dumpload.ApplyError):
        dumpload._run_designer(NoLicense(), r"srv\Base", "u", "p", "/ConfigurationRepositoryReport", [], r"C:\w\l.txt")


def test_repo_failure_message_does_not_leak_repo_password(monkeypatch):
    """Ошибка Дизайнера печатает action — в нём строка подключения к хранилищу с паролем."""
    import pytest
    from onec_metadata.apply.dumpload import ApplyError
    m = _load()

    class _FailRunner(_LogRunner):
        def run(self, cmd, timeout=600):
            self.run_calls.append(cmd)
            return 1, "__DSGN_FAIL__"

    monkeypatch.setattr("onec_metadata.apply.dumpload._put_text", lambda *a: None)
    with pytest.raises(ApplyError) as e:
        m.run_repo(_FailRunner(), r"srv\Base", "u", "ib-secret", (r"tcp://example.test/repository", "Автор А", "repo-secret"),
                   "lock", objects=["CommonModule.Example"], workdir=r"C:\w")
    assert "repo-secret" not in str(e.value) and "ib-secret" not in str(e.value)
    assert "/ConfigurationRepositoryLock" in str(e.value)
