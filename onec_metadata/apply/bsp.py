"""Фаза 5: регистрация внешних обработок/отчётов в БСП
«Дополнительные отчёты и обработки» — headless, через ENTERPRISE.

Механика (версионно-независимая проверка успеха):
- toolkit поставляет BSL-шаблон обработки-регистратора
  (`onec_metadata/templates/bsp_register_external.bsl`);
- организация один раз собирает из него .epf (build_external);
- `register_external` запускает 1С:Предприятие с /Execute регистратора и
  передаёт в /C три поля: `<целевой .epf>;<раздел>;<файл-результат>`;
- регистратор ПИШЕТ в файл-результат маркер `__ENT_OK__` при успехе или
  `Ошибка: …` при сбое (клиентский запуск кода возврата не даёт, а
  ЗаписьЖурналаРегистрации/Сообщить в /Out не попадают — поэтому именно ФАЙЛ);
- Python читает файл-результат и по нему судит об успехе.
"""
import base64
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from onec_metadata.apply.dumpload import ApplyError, _wpath
from onec_metadata.apply.runner import Runner, enterprise_cmd, mask_password

_ENT_OK = "__ENT_OK__"


def register_external(r: Runner, ib: str, user: str, pwd: str, *,
                      registrar_epf: str, target_epf: str,
                      section: str = "", log: str | None = None,
                      result_file: str | None = None,
                      timeout: int = 600) -> None:
    """Зарегистрировать target_epf в справочнике «Дополнительные отчёты и
    обработки» через обработку-регистратор. section — необязательный раздел
    командного интерфейса. Только НОВАЯ обработка; обновить уже
    зарегистрированную — `update_external` (без регистратора)."""
    log = log or _wpath("bsp_register.log")
    result_file = result_file or _wpath("bsp_result.txt")

    # очистить прошлый результат, чтобы «пусто» = «регистратор не отработал»
    r.run(f"del {result_file} 2>nul & echo. >nul", timeout=60)

    c_param = f"{target_epf};{section};{result_file}"
    cmd = enterprise_cmd(ib, user, pwd, registrar_epf, c_param, log)
    r.run(cmd, timeout=timeout)

    _, content = r.run(f"chcp 65001 >nul & type {result_file}", timeout=60)
    if _ENT_OK not in content or "Ошибк" in content:
        _, logtxt = r.run(f"chcp 65001 >nul & type {log}", timeout=60)
        raise ApplyError(
            f"registration failed\ncmd: {mask_password(cmd)}\n"
            f"result: {content.strip()[:500]}\nlog: {logtxt.strip()[:1500]}")


# ---------- справочник «Дополнительные отчёты и обработки»: список, выгрузка, обновление ----------
#
# Транспорт — смоук-раннер (`apply.smoke.run_smoke`): серверный сценарий в пакетном ENTERPRISE, вердикт по
# файлу-результату. Двоичные данные идут base64 внутри сценария (загрузка) и внутри отчёта между маркерами
# (выгрузка), поэтому класть файлы на сервер 1С не нужно. Сценарий исполняется через Выполнить(): `Возврат` в нём
# не компилируется, ранний выход — исключением.
B64_BEGIN, B64_END = "<<B64>>", "<<END>>"
_ROW = "<<ROW>>"
LIST_FIELDS = ("ИмяОбъекта", "Наименование", "Версия", "ИмяФайла", "Вид", "Публикация", "ПометкаУдаления",
               "Ответственный")

_FIND = """
Запрос = Новый Запрос("ВЫБРАТЬ ПЕРВЫЕ 2 С.Ссылка КАК Ссылка ИЗ Справочник.ДополнительныеОтчетыИОбработки КАК С
|ГДЕ С.ИмяОбъекта = &Имя И НЕ С.ПометкаУдаления
|УПОРЯДОЧИТЬ ПО Ссылка");
Запрос.УстановитьПараметр("Имя", ИмяОбъекта);
Найдено = Запрос.Выполнить().Выгрузить();
Если Найдено.Количество() <> 1 Тогда
	ВызватьИсключение "Элементов с ИмяОбъекта=" + ИмяОбъекта + " без пометки удаления: " + Найдено.Количество();
КонецЕсли;
Ссылка = Найдено[0].Ссылка;
"""

_LIST = """Отчет = "";
Запрос = Новый Запрос("ВЫБРАТЬ С.ИмяОбъекта КАК ИмяОбъекта, С.Наименование КАК Наименование, С.Версия КАК Версия,
|С.ИмяФайла КАК ИмяФайла, С.Вид КАК Вид, С.Публикация КАК Публикация, С.ПометкаУдаления КАК ПометкаУдаления,
|С.Ответственный КАК Ответственный ИЗ Справочник.ДополнительныеОтчетыИОбработки КАК С
|ГДЕ НЕ С.ЭтоГруппа И (С.Наименование ПОДОБНО &Ф ИЛИ С.ИмяОбъекта ПОДОБНО &Ф ИЛИ С.ИмяФайла ПОДОБНО &Ф)
|УПОРЯДОЧИТЬ ПО Наименование");
Запрос.УстановитьПараметр("Ф", "%" + {flt} + "%");
В = Запрос.Выполнить().Выбрать();
Пока В.Следующий() Цикл
	Значения = Новый Массив;
	Значения.Добавить(В.ИмяОбъекта);
	Значения.Добавить(В.Наименование);
	Значения.Добавить(В.Версия);
	Значения.Добавить(В.ИмяФайла);
	Значения.Добавить(В.Вид);
	Значения.Добавить(В.Публикация);
	Значения.Добавить(В.ПометкаУдаления);
	Значения.Добавить(В.Ответственный);
	Поля = Новый Массив;
	Для Каждого Значение Из Значения Цикл
		Поля.Добавить(СтрЗаменить(СтрЗаменить(Строка(Значение), Символы.Таб, " "), Символы.ПС, " "));
	КонецЦикла;
	Отчет = Отчет + Символы.ПС + "{row}" + СтрСоединить(Поля, Символы.Таб);
КонецЦикла;
"""

_FETCH = """ИмяОбъекта = {name};{find}
ДД = Ссылка.ХранилищеОбработки.Получить();
Отчет = "{b}" + Base64Строка(ДД) + "{e}";
"""

# Повторяет обновление из метаданных в БСП (ДополнительныеОтчетыИОбработки, ПоискЗаданий): ЗарегистрироватьОбработку
# очищает Команды, а с ними РегламентноеЗаданиеGUID — привязку к регзаданиям возвращаем по идентификатору команды.
_UPDATE = """ИмяОбъекта = {name};{find}
Объект = Ссылка.ПолучитьОбъект();
ВерсияДо = Объект.Версия;
КомандыДо = "";
Задания = Новый Соответствие;
Для Каждого К Из Объект.Команды Цикл
	КомандыДо = КомандыДо + К.Идентификатор + ";";
	Если ЗначениеЗаполнено(К.РегламентноеЗаданиеGUID) Тогда
		Задания.Вставить(ВРег(К.Идентификатор), К.РегламентноеЗаданиеGUID);
	КонецЕсли;
КонецЦикла;
ДД = Base64Значение({b64});
П = Новый Структура;
П.Вставить("АдресДанныхОбработки", ПоместитьВоВременноеХранилище(ДД));
П.Вставить("ЭтоОтчет", {is_report});
П.Вставить("ОтключатьКонфликтующие", Ложь);
П.Вставить("ОтключатьПубликацию", Ложь);
П.Вставить("ИмяФайла", {file});
Р = ДополнительныеОтчетыИОбработки.ЗарегистрироватьОбработку(Объект, П);
Если Не Р.Успех Тогда
	ВызватьИсключение "БСП отказала в регистрации: " + Р.ТекстОшибки;
КонецЕсли;
Если Объект.ИмяОбъекта <> ИмяОбъекта Тогда
	ВызватьИсключение "ИмяОбъекта новой версии " + Объект.ИмяОбъекта + " <> " + ИмяОбъекта + " - не записываю";
КонецЕсли;
КомандыПосле = "";
Для Каждого К Из Объект.Команды Цикл
	КомандыПосле = КомандыПосле + К.Идентификатор + ";";
	GUID = Задания.Получить(ВРег(К.Идентификатор));
	Если GUID <> Неопределено Тогда
		К.РегламентноеЗаданиеGUID = GUID;
		Задания.Удалить(ВРег(К.Идентификатор));
	КонецЕсли;
КонецЦикла;
Если Задания.Количество() > 0 Тогда
	Пропали = "";
	Для Каждого КЗ Из Задания Цикл
		Пропали = Пропали + КЗ.Ключ + ";";
	КонецЦикла;
	ВызватьИсключение "В новой версии нет команд с регламентным заданием (" + Пропали + ") - не записываю";
КонецЕсли;
Объект.ХранилищеОбработки = Новый ХранилищеЗначения(ДД, Новый СжатиеДанных(9));
Объект.Записать();
Отчет = "Обновлено: " + Объект.Наименование + " | версия " + ВерсияДо + " -> " + Объект.Версия
	+ " | ответственный " + Объект.Ответственный
	+ Символы.ПС + "Команды до: " + КомандыДо + Символы.ПС + "Команды после: " + КомандыПосле;
"""


def bsl_str(s: str) -> str:
    """Строковый литерал BSL: кавычки удваиваются."""
    return '"' + s.replace('"', '""') + '"'


def b64_from_report(report: str) -> bytes:
    """Двоичные данные из отчёта сценария: между маркерами, переводы строк и хвост раннера не мешают."""
    m = re.search(re.escape(B64_BEGIN) + r"\s*([A-Za-z0-9+/=\s]*?)\s*" + re.escape(B64_END), report)
    if not m:
        # содержимое отчёта не показываем: в нём может быть сам файл обработки
        raise ApplyError(f"в отчёте сценария нет двоичных данных между маркерами (длина отчёта {len(report)})")
    return base64.b64decode(re.sub(r"\s", "", m.group(1)), validate=True)


def list_scenario(flt: str = "") -> str:
    return _LIST.format(flt=bsl_str(flt), row=_ROW)


def fetch_scenario(object_name: str) -> str:
    return _FETCH.format(name=bsl_str(object_name), find=_FIND, b=B64_BEGIN, e=B64_END)


def update_scenario(object_name: str, data: bytes, *, file_name: str, is_report: bool) -> str:
    return _UPDATE.format(name=bsl_str(object_name), find=_FIND, b64=bsl_str(base64.b64encode(data).decode()),
                          is_report="Истина" if is_report else "Ложь", file=bsl_str(file_name))


def _smoke(r, ib, user, pwd, scenario: str, *, epf: str, workdir: str, timeout: int) -> str:
    from onec_metadata.apply.smoke import run_smoke  # smoke тянет external → не грузить при импорте bsp
    try:
        return run_smoke(r, ib, user, pwd, scenario_text=scenario, epf=epf, workdir=workdir, timeout=timeout)
    except ApplyError as e:
        # платформа цитирует строку сценария с ошибкой, а в ней — файл обработки в base64
        raise ApplyError(re.sub(r"[A-Za-z0-9+/=]{100,}", "<данные>", str(e))) from None


def list_external(r, ib: str, user: str, pwd: str, *, epf: str, workdir: str, flt: str = "",
                  timeout: int = 900) -> list[dict]:
    """Элементы справочника (без групп), фильтр — подстрока имени объекта, наименования или имени файла.
    epf — собранный смоук-раннер (`smoke.deploy_smoke_runner`)."""
    report = _smoke(r, ib, user, pwd, list_scenario(flt), epf=epf, workdir=workdir, timeout=timeout)
    rows = []
    for line in report.splitlines():
        if line.startswith(_ROW):
            rows.append(dict(zip(LIST_FIELDS, line[len(_ROW):].split("\t"))))
    return rows


def fetch_external(r, ib: str, user: str, pwd: str, *, object_name: str, epf: str, workdir: str,
                   timeout: int = 900) -> bytes:
    """Текущий файл обработки из справочника (ровно один элемент с этим ИмяОбъекта без пометки удаления)."""
    report = _smoke(r, ib, user, pwd, fetch_scenario(object_name), epf=epf, workdir=workdir, timeout=timeout)
    return b64_from_report(report)


@dataclass
class UpdateResult:
    changed: bool          # False — в базе уже этот файл, запись не делалась
    backup: Path          # прежняя версия из базы
    sha256: str            # хеш загруженного файла
    report: str = ""       # отчёт сценария обновления: версия до/после, ответственный, команды


def update_external(r, ib: str, user: str, pwd: str, *, data: bytes, object_name: str, file_name: str,
                    is_report: bool, backup: Path, epf: str, workdir: str, timeout: int = 900) -> UpdateResult:
    """Обновить зарегистрированную обработку так же, как кнопка «Загрузить из файла»: бэкап текущей версии →
    хеш тот же — выход без записи → регистрация через БСП с возвратом привязки регзаданий → повторная выгрузка
    и сверка sha256. ApplyError, если хеш в базе после записи не совпал. БСП ставит Ответственный = текущий
    пользователь; привязку команд к регзаданиям сценарий возвращает, пропажа такой команды — отказ без записи."""
    kw = dict(epf=epf, workdir=workdir, timeout=timeout)
    want = hashlib.sha256(data).hexdigest()
    old = fetch_external(r, ib, user, pwd, object_name=object_name, **kw)
    backup.parent.mkdir(parents=True, exist_ok=True)
    with open(backup, "xb") as f:   # прежний бэкап не перезаписываем: он может быть единственной копией
        f.write(old)
    if hashlib.sha256(old).hexdigest() == want:
        return UpdateResult(False, backup, want)
    report = _smoke(r, ib, user, pwd, update_scenario(object_name, data, file_name=file_name, is_report=is_report),
                    **kw)
    got = hashlib.sha256(fetch_external(r, ib, user, pwd, object_name=object_name, **kw)).hexdigest()
    if got != want:
        raise ApplyError(f"после обновления в базе другой файл: sha256 {got[:16]} вместо {want[:16]}; "
                         f"прежняя версия — {backup}")
    return UpdateResult(True, backup, want, report)
