"""Живой прогон `repo update --version N` на изолированной синтетической файловой базе со своим хранилищем.

Нужны платформа и лицензия, поэтому по умолчанию пропускается:
  ONEC_LIVE_REPO_TEST=1 ONEC_1CV8_BIN="C:\\Program Files\\1cv8\\<версия>\\bin\\1cv8.exe" pytest tests/test_repo_version_live.py

База и хранилище создаются во временном каталоге теста; ни реестр баз, ни рабочие базы не участвуют.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import designer_sync as ds  # noqa: E402
from onec_metadata.apply.runner import make_runner  # noqa: E402

BIN = os.environ.get("ONEC_1CV8_BIN", "")
pytestmark = pytest.mark.skipif(os.name != "nt" or os.environ.get("ONEC_LIVE_REPO_TEST") != "1" or not BIN,
                                reason="живой прогон: ONEC_LIVE_REPO_TEST=1 и ONEC_1CV8_BIN")


def _platform(tmp, *args):
    log = tmp / "platform.log"
    p = subprocess.run([BIN, *args, "/DisableStartupDialogs", "/DisableStartupMessages", "/Out", str(log)], timeout=300)
    text = log.read_bytes().decode("utf-8-sig", errors="replace") if log.is_file() else ""
    assert p.returncode == 0, text or p.returncode


def _files(root):
    """Содержимое выгрузки; ConfigDumpInfo — служебный (версии объектов), к составу конфигурации не относится."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and p.name != "ConfigDumpInfo.xml"}


def test_update_to_version_restores_that_version(tmp_path):
    base, repo, wd = tmp_path / "base", tmp_path / "repo", tmp_path / "wd"
    wd.mkdir()
    receiver = tmp_path / "receiver"           # к хранилищу не подключена: только получает версии
    repo_args = ["/ConfigurationRepositoryF", str(repo), "/ConfigurationRepositoryN", "demo",
                 "/ConfigurationRepositoryP", "demo"]

    def designer(ib, *args):
        _platform(tmp_path, "DESIGNER", f"/F{ib}", *args)

    def tool(op, ib=base, **kw):
        """Проверяемый код инструмента; логин ИБ пустой — в новой базе пользователей нет."""
        ds.run_repo(make_runner(""), str(ib), "", "", (str(repo), "demo", "demo"), op, workdir=str(wd), **kw)

    def dump(name, ib=base):
        out = tmp_path / name
        out.mkdir()
        designer(ib, "/DumpConfigToFiles", str(out))
        return out

    for ib in (base, receiver):
        _platform(tmp_path, "CREATEINFOBASE", f"File={ib};")
    designer(base, *repo_args, "/ConfigurationRepositoryCreate")
    src = dump("src")
    config = src / "Configuration.xml"
    name = re.search(r"<Name>(\w+)</Name>", config.read_text("utf-8-sig")).group(1)
    reference = {}
    for comment in ("первая", "вторая", "третья"):
        text = re.sub(r"<Comment ?/>|<Comment>.*?</Comment>", f"<Comment>{comment}</Comment>",
                      config.read_text("utf-8-sig"), count=1)
        tool("lock", objects=[f"Configuration.{name}"])
        config.write_text(text, encoding="utf-8-sig")
        designer(base, "/LoadConfigFromFiles", str(src), "-files", str(config))
        tool("commit", objects=[f"Configuration.{name}"], comment=comment)
        reference[comment] = _files(dump(f"ref_{comment}"))
        assert comment.encode() in reference[comment]["Configuration.xml"]
    assert reference["первая"] != reference["вторая"] != reference["третья"]

    # версия 1 — создание хранилища, поэтому помещения выше — версии 2, 3 и 4
    for step, (version, comment) in enumerate([(2, "первая"), (3, "вторая"), (None, "третья"), (2, "первая")]):
        tool("update", receiver, version=version, force=True)
        assert _files(dump(f"got_{step}", receiver)) == reference[comment], (version, comment)

    # база, подключённая к хранилищу: платформа рапортует об успехе, но назад не откатывает — отсюда
    # предупреждение инструмента. Тест упал здесь — поведение платформы изменилось, предупреждение пора снять
    tool("update", version=2, force=True)
    assert _files(dump("bound")) == reference["третья"]
