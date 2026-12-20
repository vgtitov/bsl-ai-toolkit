---
name: 1c-metadata
description: Программное редактирование метаданных/форм/СКД 1С (оба формата — Конфигуратор-XML и EDT .mdo/.form/.rights/.mxlx/.dcs) с гарантией round-trip. ОБЯЗАТЕЛЬНО используй, когда нужно программно добавить колонку в печатную форму (макет), поле/запрос в СКД отчёта, реквизит справочника/документа — вместо ручной правки XML или отказа «только человек в IDE». Активируйся на «добавь колонку в печатную форму», «добавь поле в СКД/прайс», «добавь реквизит», «поправь макет». НЕ для BSL-кода (1c-dev) и НЕ для операций вне каталога покрытия.
---

# 1c-metadata — структурные правки метаданных 1С

## Локализация (сначала, если есть)
Если в скилле есть каталог `references/local/` — прочитай его ПЕРЕД работой: `version-stack.md`
(версии платформы/библиотек, режим совместимости, префиксы ТВОЕЙ компании) и остальные карты.
При противоречии локальное побеждает generic. Контракт — `docs/SKILL_LOCALIZATION.md` toolkit.

Ядро: `onec_metadata/` (Python, lxml). CLI: `bin/1c-meta`. Каталог покрытия:
`onec_metadata/catalog.py` — операции вне каталога делает человек в IDE.

## Железные правила
1. **Только тест-база.** Загрузка изменений — исключительно в тестовую ИБ
   (напр. `localhost\<testbase>`). В прод — человек, после приёмки.
2. **Round-trip обязателен.** После загрузки: повторная выгрузка → diff
   с эталоном == строго целевые файлы (`apply.dumpload.roundtrip_verify`).
   Без чистого round-trip правка не считается выполненной.
3. **Минимальный дифф.** Формат-слой (`formats/configurator.py`) даёт
   byte-perfect round-trip (BOM/CRLF/табы); операции меняют только целевые
   узлы. Никогда не переформатируй XML вручную/другими инструментами.
4. **BSL после правки кода** — если задет `*.bsl`, прогони BSL Language Server.
5. **Смок-валидатор СКД (ENFORCED, офлайн)** — после любой правки схемы компоновки:
   `1c-meta scd validate <Schema.xml>` (exit 1 = поломка: пропал набор, поле без
   dataPath, дубль поля, битая связь наборов, невалидный XML). До загрузки в 1С.
6. **Класс поля СКД перед добавлением в группировку.** Поле выводится в выбранных полях группировки, только
   если оно: поле группировки | **реквизит поля группировки** (`dataPath` через точку — `Номенклатура.Артикул`) |
   ресурс (`totalField`). Иначе — `Поле ... не может быть использовано в группировке ...`. Для обычного
   (неагрегатного) атрибута правильный класс — **реквизит**, не ресурс: в структуре «Таблица» ресурсы уходят в
   ячейки на пересечении строк и колонок, а не в колонку строки. Перед правкой посмотреть, как объявлены уже
   работающие неагрегатные поля этой же группировки, и повторить их класс. Проверить `РасположениеРеквизитов`
   (умолчание «Вместе с владельцем» → колонки склеиваются с владельцем; для отдельных колонок нужно `Отдельно`).
   Подробно — `references/skd-fields-in-groupings.md`.
7. **Объект расширения в типовом интерфейсе — через `ПодключаемыеОтчетыИОбработки`.**
   `СведенияОВнешнейОбработке()` работает ТОЛЬКО для внешних файлов `.erf`/`.epf` в справочнике
   `ДополнительныеОтчетыИОбработки` (БСП поднимает их из `ХранилищеОбработки` через
   `ВнешниеОтчеты.Создать`). Для отчёта/обработки ВНУТРИ расширения она не вызывается никогда.
   Штатный путь: заимствовать подсистему `ПодключаемыеОтчетыИОбработки`, включить в её состав свой
   объект, в модуле менеджера определить `ПриОпределенииНастроек` + парную процедуру
   (`ДобавитьКомандыПечати` / `ДобавитьКомандыОтчетов` / `НастроитьВариантыОтчета` /
   `ДобавитьКомандыЗаполнения` / `ДобавитьКомандыСозданияНаОсновании`).
   Подробно, включая рецепт печатной формы с макетом Word — `references/bsp-extension-attachable-objects.md`.
8. **Scope-guard «не тронул незатронутое» (ENFORCED, офлайн)** — property-level
   diff `onec_metadata/apply/scope_guard.assert_in_scope(before, after, scope)`
   БЕЗ тест-базы блокирует дрейф свойств у объектов, которые правка менять не
   должна была (дополняет файловый `roundtrip_verify` до уровня свойств).

## Форматы
Оба формата исходников: Конфигуратор (`Объект.xml`, `Rights.xml`, `Template.xml`,
`Form.xml`) и EDT (`Объект.mdo`, `Rights.rights`, `Template.mxlx`, `Form.form`,
`.dcs`) — диспетчеризация по расширению, стиль файла (BOM/EOL/табы) сохраняется.
EDT-нюансы: `.mdo` опускает свойства со значением по умолчанию EMF-модели EDT
(проверено эмпирически на выгрузке ERP: свойство отсутствует ⇔ дефолт; дефолт EDT
≠ дефолт UI Конфигуратора — пример fullTextSearch) — поэтому `set-property` на
отсутствующем свойстве отказывает предусловием; тип реквизита формы в EDT-нотации
(`String`, `CatalogRef.Имя`), а не `xs:`/`cfg:`. Бинарный `Template.bin` вне scope.

## Объект целиком: создать, заимствовать, удалить (`1c-meta object`)
Новый объект — НЕ клоном соседа и НЕ ручным XML: `object add` пишет эталон, снятый у самого EDT, и строку в
манифесте, оба формата. Виды: CommonModule, InformationRegister, AccumulationRegister, Catalog, Document, Enum,
Constant, DataProcessor, Report, EventSubscription, ScheduledJob, HTTPService, Role, CommonForm (остальные — пока
человек в IDE,
`onec_metadata/COVERAGE_MAP.md`).
```
1c-meta object add   --src <src EDT | выгрузка> --kind Справочник --name анТовары --synonym ru=Товары
1c-meta object add   --src … --kind CommonModule --name анРабота --context server|server-call|client|client-server|global [--privileged]
1c-meta object add   --src … --kind InformationRegister --name анЦены --periodicity Month --write-mode Independent
1c-meta object add   --src … --kind AccumulationRegister --name анОстатки --register-type Balance|Turnovers
1c-meta object adopt --src <расширение> --base <основная конфигурация, тот же формат> --ref Catalog.Валюты
1c-meta object add   --src … --kind ПодпискаНаСобытие --name анТоварыПередЗаписью \
    --source СправочникОбъект.Товары [--source …] --event ПередЗаписью --handler анОбработчики.ТоварыПередЗаписью
1c-meta object sources --src … --name анТоварыПередЗаписью --add DocumentObject.Заказ [--remove …]
1c-meta object add   --src … --kind РегламентноеЗадание --name анОбмен --method анОбмен.Выполнить \
    [--predefined true] [--use false] [--restart-count 3 --restart-interval 10] [--repeat-seconds 900] \
    [--description …] [--key …]
1c-meta object add   --src … --kind HTTPService --name анСклад --root-url wms [--reuse-sessions AutoUse] [--session-max-age 20]
1c-meta http add-template --src … --service анСклад --name Остатки --template /stocks/{Склад} [--synonym ru=…]
1c-meta http add-method   --src … --service анСклад --template Остатки --name Получить [--http POST] [--handler …]
1c-meta object add   --src … --kind Role --name анДоступСклад     # + пустой файл прав
1c-meta role grant <Roles/анДоступСклад/Ext/Rights.xml | Rights.rights> \
    --ref HTTPService.анСклад.URLTemplate.Остатки.Method.Получить --right Use
1c-meta object add   --src … --kind CommonForm --name анНастройки  # + пустая форма, дальше form add-…
1c-meta object delete --src … --ref Catalog.анТовары
```
- В расширении имя своего объекта — с `namePrefix` (`ан`), иначе отказ. Если команда договорилась о другом
  префиксе, чем `NamePrefix` в манифесте, — `--name-prefix <префикс>`, не подмена манифеста.
- Подписка и задание: обработчик/метод — экспортная процедура общего модуля, который есть в проекте; источник —
  объект проекта (в расширении объект типовой сначала `adopt`). Сначала пишется процедура, потом привязка —
  как требует и EDT. `delete` подсказывает, что процедура осталась в модуле.
- HTTP-сервис: функцию-обработчик `<Шаблон><Метод>(Запрос)` в модуле сервиса пишешь сам (движок
  предупреждает, если её нет); право `Use` выдаётся на МЕТОД, не на сервис. Публикация на веб-сервере и
  пользователь под сервис — не метаданные, это админ.
- Новое ПРЕДОПРЕДЕЛЁННОЕ регламентное задание после выката может не стартовать по расписанию, пока его не
  пересохранят в базе — после обновления проверь запуск, а не только загрузку.
- `adopt` пишет ссылку на объект типовой и значения контролируемых свойств из неё. EDT MCP
  `adopt_metadata_object` (плагин 2.6.1) ссылку НЕ пишет — для заимствования предпочитай движок.
- `delete` отказывает, пока на объект есть ссылки (список «файл:строка»); заимствованный — только без своего.
- Реквизиты, измерения, ресурсы — дальше `child add`; свойства — `set-property`.
- После: EDT — `resync_to_disk` и `get_project_errors`; Конфигуратор — загрузка в тест-базу и round-trip.

## Порядок операции
```
1c-meta detect <root>                  # формат дерева: CONFIGURATOR | EDT
cp -r <src> <src>_before               # эталон для verify
1c-meta template add-column <Макет.xml> --after "<ЗаголовокЯкоря>" \
    --header "<НовыйЗаголовок>" --parameter <ИмяПараметра>
1c-meta scd add-field <Schema.xml> --dataset <ИмяНабора> \
    --field X --data-path X --title "..."
1c-meta scd get-query|set-query ... --from-file q.sql
1c-meta attr add <Объект.xml> --name X --type xs:string --synonym "..."
1c-meta form set-style <Form.form|Form.xml> --item <Элемент|.> \
    --set backColor=style:<ЦветСтиля> --set font=style:<ШрифтСтиля>   # оформление в свойствах формы
1c-meta form lint <Form.form|Form.xml> [--langs ru,en]              # языки, токены стиля, панель, направление/заголовок групп
1c-meta form add-group <Form.xml> --name <Группа> [--parent <Группа|.>] [--position first|last|before:X|after:X]
1c-meta form add-decoration <Form.xml> --name <Надпись> [--parent …] [--position …] [--kind Label|Picture]
1c-meta form move <Form.xml> --name <Элемент> --parent <Группа|.> [--position …]   # структура: Конфигуратор (СНГ)
1c-meta form set-title <Form.xml> --name <Элемент> --title ru=<Текст> --title en=<Text>
1c-meta form add-table <Form.xml> --name <Таблица> --data-path Объект.<ТЧ> [--parent …] [--position …]
1c-meta form add-column <Form.xml> --name <Колонка> --parent <Таблица|ГруппаКолонок> --data-path Объект.<ТЧ>.<Реквизит>
1c-meta form add-column-group <Form.xml> --name <Группа> --parent <Таблица|ГруппаКолонок>
1c-meta form add-group <Form.xml> --name <Группа> --kind Pages|Page [--parent <ГруппаСтраниц>]  # страницы
1c-meta form add-command <Form.xml> --name <Команда> --title ru=<Текст> [--action <Обработчик>]
1c-meta form add-button <Form.xml> --name <Кнопка> --command Form.Command.<Команда> [--parent …]
1c-meta form add-event <Form.xml> --event OnCreateAtServer --handler <Процедура>
1c-meta form add-checkbox <Form.xml> --name <Флажок> --data-path Объект.<Реквизит> [--parent …]
1c-meta form add-list <Form.xml> --name Список --main-table Catalog.<Имя> [--main]
1c-meta form remove <Form.xml> --name <Элемент>
1c-meta subsystem remove-content <Подсистема.xml|.mdo> --ref Document.<Имя>
# затем python: onec_metadata.apply — upload_tree → load_extension →
# dump_extension → fetch_tree → roundtrip_verify(before, after, {целевые файлы})
```
Exit 2 = ошибка предусловия (якорь не найден / дубль) — файлы не изменены.

## Смоук-сценарии (боевые уроки)
Сценарий выполняется через `Выполнить()` — **нельзя объявлять Функция/Процедура**, только операторы
инлайном. Не называть переменные и псевдоним таблиц зарезервированными словами (`И`, `НЕ`, `ИЛИ`).
Состав полей незнакомого объекта проверять по выгрузке/`Метаданные` ДО написания запроса, а не по
памяти. `ВнешниеОтчеты.Подключить` на базе без маски `DisableUnsafeActionProtection` вешает пакетный
сеанс насмерть — проверять объект расширения через `Отчеты.<Имя>.Создать()` либо поднимать схему из
XML через `СериализаторXDTO`. Мутации — только в транзакции с откатом и контрольным запросом после.
Подробно — `references/smoke-runner-gotchas.md`.

## Известные ловушки инструментов (читать до правки)
`references/edt-mcp-known-issues.md` — EDT MCP (модальное окно вместо «таймаута», форматы типа,
заимствование перед ссылочным типом, чего MCP не умеет вовсе), EDT + git (метаданные молча
откатываются мержами, коллизия id в форме), пакетный деплой расширения (безопасный режим гасит
перехваты, «ошибка формата потока», сборка из файлов). Все пункты — про операции, которые
возвращают успех при неверном результате.

## Транспорт и доступ (боевые уроки)
- Кириллические имена Windows→Mac: только `chcp 65001` + `tar` (не zip).
- SSH-алиас с пробелом в имени пользователя: `User "<Имя С Пробелом>"` в кавычках.
- Пароль ИБ не хранить в коде/логах (`runner.mask_password`).

## Ссылки
Перед работой посмотреть, нет ли уже готового ответа (сначала искать, потом писать своё):
- `docs/testing-ladder.md` — какой ступенью что проверять (статика → batch → компоновка → интерфейс → фреймворки);
- `docs/create-object-in-extension.md` — создание нового объекта/копии объекта в расширении;
- `docs/setup-actions-required.md` — предпосылки окружения, в т.ч. защита от опасных действий (вешает пакетные сеансы);
- `docs/data-access-architecture.md` — чтение ДАННЫХ живой базы (другая ось, чем проверка поведения);
- `docs/onec-work-mechanisms.md` — механизмы платформы.

Документация модуля: `onec_metadata/README.md` (архитектура, CLI, настройки,
дорожная карта Фаз 2–5, известные ограничения). Кейсы конкретных организаций и
их настройки — в приватных репозиториях настроек, не в этом (публичном) toolkit.
