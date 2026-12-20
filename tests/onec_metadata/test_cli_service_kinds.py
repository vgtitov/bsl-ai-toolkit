# DISCIPLINE_ALLOW_TEST_EDIT: новые подкоманды и параметры CLI (подписка, задание, синоним child add)
"""CLI 1c-meta: подписка на событие, регламентное задание, источники подписки, синоним `child add`."""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[2]
CLI = ROOT / "bin" / "1c-meta"
SKEL = ROOT / "tests" / "fixtures" / "objects" / "skeleton"


def run(*args):
    return subprocess.run([sys.executable, str(CLI), *args], capture_output=True, text=True, encoding="utf-8")


def prepared(tmp_path):
    src = tmp_path / "edt"
    shutil.copytree(SKEL / "edt_base", src)
    assert run("object", "add", "--src", str(src), "--kind", "CommonModule", "--name", "Обработчики",
               "--context", "server").returncode == 0
    assert run("object", "add", "--src", str(src), "--kind", "Catalog", "--name", "Товары").returncode == 0
    assert run("object", "add", "--src", str(src), "--kind", "Document", "--name", "Заказ").returncode == 0
    (src / "CommonModules" / "Обработчики" / "Module.bsl").write_text(
        "Процедура ПередЗаписью(Источник, Отказ) Экспорт\nКонецПроцедуры\n"
        "Процедура Обмен() Экспорт\nКонецПроцедуры\n", encoding="utf-8")
    return src


def test_subscription_add_sources_delete(tmp_path):
    src = prepared(tmp_path)
    r = run("object", "add", "--src", str(src), "--kind", "ПодпискаНаСобытие", "--name", "ПередЗаписью",
            "--synonym", "ru=Перед записью", "--source", "СправочникОбъект.Товары",
            "--event", "ПередЗаписью", "--handler", "Обработчики.ПередЗаписью")
    assert r.returncode == 0, r.stderr
    r = run("object", "sources", "--src", str(src), "--name", "ПередЗаписью", "--add", "DocumentObject.Заказ")
    assert r.returncode == 0 and "CatalogObject.Товары, DocumentObject.Заказ" in r.stdout, r.stderr
    r = run("object", "sources", "--src", str(src), "--name", "ПередЗаписью", "--add", "DocumentObject.Заказ")
    assert r.returncode == 2 and "уже есть" in r.stderr
    r = run("object", "delete", "--src", str(src), "--ref", "EventSubscription.ПередЗаписью")
    assert r.returncode == 0 and "осталась в общем модуле" in r.stderr, r.stderr


def test_subscription_requires_its_options(tmp_path):
    src = prepared(tmp_path)
    r = run("object", "add", "--src", str(src), "--kind", "EventSubscription", "--name", "П")
    assert r.returncode == 2 and "хотя бы один --source" in r.stderr
    r = run("object", "add", "--src", str(src), "--kind", "Catalog", "--name", "П", "--event", "OnWrite")
    assert r.returncode == 2 and "только для подписки" in r.stderr


def test_job_with_schedule_and_predefined_hint(tmp_path):
    src = prepared(tmp_path)
    r = run("object", "add", "--src", str(src), "--kind", "РегламентноеЗадание", "--name", "Обмен",
            "--method", "ОбщийМодуль.Обработчики.Обмен", "--predefined", "true", "--use", "false",
            "--restart-count", "1", "--restart-interval", "60", "--repeat-seconds", "900")
    assert r.returncode == 0, r.stderr
    assert "пересохранят" in r.stdout
    assert (src / "ScheduledJobs" / "Обмен" / "Schedule.schedule").is_file()
    r = run("object", "add", "--src", str(src), "--kind", "ScheduledJob", "--name", "Другое")
    assert r.returncode == 2 and "ОбщийМодуль.Процедура" in r.stderr


def test_child_add_synonym_languages(tmp_path):
    src = prepared(tmp_path)
    mdo = src / "Catalogs" / "Товары" / "Товары.mdo"
    donor = ROOT / "tests" / "onec_metadata" / "fixtures" / "catalog.mdo"
    r = run("child", "add", str(mdo), "--kind", "Attribute", "--name", "Артикул", "--type", "String",
            "--synonym", "ru=Артикул", "--synonym", "en=SKU", "--donor", str(donor))
    assert r.returncode == 0, r.stderr
    text = mdo.read_text(encoding="utf-8")
    assert "<key>en</key>" in text and "<value>SKU</value>" in text
    r = run("child", "add", str(mdo), "--kind", "Attribute", "--name", "Код", "--type", "String",
            "--synonym", "ru=Код", "--synonym", "ru=Ещё")
    assert r.returncode == 2 and "язык один раз" in r.stderr


def test_http_service_template_method_role(tmp_path):
    src = tmp_path / "cfg"
    shutil.copytree(SKEL / "cfg_base", src)
    r = run("object", "add", "--src", str(src), "--kind", "HTTPСервис", "--name", "Склад", "--root-url", "wms",
            "--reuse-sessions", "Use")
    assert r.returncode == 0, r.stderr
    r = run("http", "add-template", "--src", str(src), "--service", "Склад", "--name", "Остатки",
            "--template", "/stocks", "--synonym", "ru=Остатки")
    assert r.returncode == 0, r.stderr
    r = run("http", "add-method", "--src", str(src), "--service", "Склад", "--template", "Остатки",
            "--name", "Записать", "--http", "POST")
    assert r.returncode == 0 and "HTTPService.Склад.URLTemplate.Остатки.Method.Записать" in r.stdout, r.stderr
    assert "нет функции ОстаткиЗаписать" in r.stderr
    assert run("object", "add", "--src", str(src), "--kind", "Роль", "--name", "Р").returncode == 0
    r = run("role", "grant", str(src / "Roles" / "Р" / "Ext" / "Rights.xml"),
            "--ref", "HTTPService.Склад.URLTemplate.Остатки.Method.Записать", "--right", "Use")
    assert r.returncode == 0, r.stderr
    r = run("object", "add", "--src", str(src), "--kind", "HTTPService", "--name", "Без")
    assert r.returncode == 2 and "--root-url" in r.stderr
