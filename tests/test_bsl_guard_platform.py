"""bsl_guard: поведение платформы, которое компиляция и BSL LS не показывают.

Каждое правило — реальный дефект, пойманный только в рантайме. На правило: срабатывает и
молчит на законном коде.
"""
import importlib
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


def _codes(text, filename="X.bsl"):
    sys.path.insert(0, str(SCRIPTS_DIR))
    mod = importlib.reload(importlib.import_module("bsl_guard"))
    return [f.code for f in mod.scan_text(text, filename)]


def test_this_object_in_managed_app_module():
    text = ('&НаКлиенте\nПроцедура ПриНачалеРаботыСистемы()\n'
            '    О = Новый ОписаниеОповещения("Проц", ЭтотОбъект);\nКонецПроцедуры\n')
    assert "this-object-in-app-module" in _codes(text, "Ext/ManagedApplicationModule.bsl")
    assert "this-object-in-app-module" not in _codes(text, "Forms/Форма/Ext/Form/Module.bsl")


def test_cancel_set_in_after_interceptor():
    text = ('&После("ПередЗаписью")\nПроцедура Расш_ПередЗаписьюПосле(Отказ, РежимЗаписи)\n'
            '    Если Ошибка() Тогда\n        Отказ = Истина;\n    КонецЕсли;\nКонецПроцедуры\n')
    assert _codes(text).count("cancel-in-after") == 1


def test_cancel_in_before_only_reset_flagged():
    raise_ = ('&Перед("ПередЗаписью")\nПроцедура Расш_ПередЗаписьюПеред(Отказ)\n'
              '    Отказ = Истина;\nКонецПроцедуры\n')
    reset = raise_.replace("Отказ = Истина", "Отказ = Ложь")
    assert "cancel-in-after" not in _codes(raise_)
    assert "cancel-in-after" in _codes(reset)


def test_cancel_comparison_and_plain_procedure_silent():
    text = ('&После("ПередЗаписью")\nПроцедура Расш_ПередЗаписьюПосле(Отказ)\n'
            '    Если Отказ = Истина Тогда Возврат; КонецЕсли;\nКонецПроцедуры\n'
            'Процедура ПередЗаписью(Отказ)\n    Отказ = Истина;\nКонецПроцедуры\n')
    assert "cancel-in-after" not in _codes(text)


def test_tristate_property_as_boolean():
    bad = ('Процедура П()\n    Если Не Элементы.Поле.АвтоОтметкаНезаполненного Тогда\n'
           '        Возврат;\n    КонецЕсли;\nКонецПроцедуры\n')
    ok = bad.replace("Не Элементы.Поле.АвтоОтметкаНезаполненного",
                     "Элементы.Поле.АвтоОтметкаНезаполненного <> Истина")
    assert "tristate-as-boolean" in _codes(bad)
    assert "tristate-as-boolean" not in _codes(ok)


def test_reuse_module_internal_call(tmp_path):
    text = ('Функция Хранилище() Экспорт\n    Возврат Новый Соответствие;\nКонецФункции\n'
            'Процедура Поместить(Ключ, Значение) Экспорт\n'
            '    Хранилище().Вставить(Ключ, Значение);\nКонецПроцедуры\n')
    cached = str(Path("CommonModules") / "КэшПодключенийПовтИсп" / "Ext" / "Module.bsl")
    plain = str(Path("CommonModules") / "КэшПодключений" / "Ext" / "Module.bsl")
    assert _codes(text, cached).count("reuse-internal-call") == 1
    assert "reuse-internal-call" not in _codes(text, plain)


def test_reuse_module_exported_procedure_has_no_cached_value() -> None:
    text = ("Procedure LogIt() Export\nEndProcedure\n"
            "Procedure Run()\n    LogIt();\nEndProcedure\n")
    assert "reuse-internal-call" not in _codes(text, "ExampleCached/Ext/Module.bsl")


def test_wait_jobs_outside_loop():
    bad = ('Процедура П(Задания)\n    ФоновыеЗадания.ОжидатьЗавершенияВыполнения(Задания);\n'
           'КонецПроцедуры\n')
    ok = ('Процедура П(Задания)\n    Пока ЕстьАктивные(Задания) Цикл\n'
          '        ФоновыеЗадания.ОжидатьЗавершенияВыполнения(Задания, 1);\n'
          '    КонецЦикла;\nКонецПроцедуры\n')
    assert "wait-jobs-returns-early" in _codes(bad)
    assert "wait-jobs-returns-early" not in _codes(ok)


def test_mail_without_copy_lock_check():
    bad = ('Процедура П(Учетка, Письмо)\n'
           '    РаботаСПочтовымиСообщениями.ОтправитьПисьмо(Учетка, Письмо);\nКонецПроцедуры\n')
    ok = bad.replace("    Работа", "    Если БлокировкаРаботыСВнешнимиРесурсами."
                     "РаботаСВнешнимиРесурсамиЗаблокирована() Тогда Возврат; КонецЕсли;\n    Работа")
    assert "mail-ignores-copy-lock" in _codes(bad)
    assert "mail-ignores-copy-lock" not in _codes(ok)


def test_new_codes_accept_ignore_mark():
    text = ('&После("ПередЗаписью")\nПроцедура Расш_ПередЗаписьюПосле(Отказ)\n'
            '    Отказ = Истина; // bsl-guard: ignore cancel-in-after - проверка на стенде\n'
            'КонецПроцедуры\n')
    assert _codes(text) == []
