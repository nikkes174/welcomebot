## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

Rules:
- When graphify-out/graph.json exists, use the graph before your first grep, search or source-file read for a codebase question, and put this rule in every subagent prompt that explores code. For a precise structural lookup, run a terse `file:line` command — `graphify def NAME`, `graphify callers NAME` / `graphify callees NAME` (add `--depth 3` for callers of callers), `graphify chain FROM TO`, `graphify importers FILE`, `graphify tests NAME`, or `graphify outline FILE`; `callers` already cross-checks with rg, so do not grep again to confirm. Use `graphify query "<question>"` for a broad question about how a feature spans files. Read raw files only for the lines these commands point to. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. When the answer is under a Markdown heading, `graphify section "<heading>"` prints that section's text, so the .md need not be opened. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- Dirty graphify-out/ files are expected after hooks or incremental updates; dirty graph files are not a reason to skip graphify. Only skip graphify if the task is about stale or incorrect graph output, or the user explicitly says not to use it.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- A committed graphify-out/graph.json is rewritten whole on every build, so a large diff to it in a pull request is expected. Do not flag it as churn or suggest skipping the graph rebuild or its hooks.


# Задача: формирование полноценного AGENTS.md

Необходимо дополнить существующий AGENTS.md проекта Welcomebot постоянными инструкциями для ИИ-агентов.

Существующий раздел `## graphify` сохранить полностью, без изменений и сокращений.

Перед дополнением файла изучить фактическую архитектуру проекта, зависимости, структуру каталогов, модели данных, конфигурацию и существующие тесты.

Не описывать несуществующие компоненты как реализованные.

Добавить следующие разделы на английском языке.

## 1. Project Overview

Welcomebot — коммерческий Telegram-бот проекта SHURA.FITS, предназначенный для продажи авторских тренировочных протоколов, выдачи оплаченных материалов и управления доступом пользователей к закрытым Telegram-группам.

Основные направления функциональности:

- Telegram Bot API.
- Продажа тренировочных протоколов.
- Продажа полного комплекта протоколов.
- Интеграция с YooKassa.
- Выдача оплаченных материалов.
- Управление доступом к закрытым группам.
- Административная панель.
- Управление товарами и ценами.
- Фоновые задачи и напоминания.
- Хранение заказов и пользовательских данных.

Указать фактический технологический стек и структуру проекта после анализа репозитория.

## 2. General Development Rules

- Перед реализацией задачи изучать существующую архитектуру.
- Использовать Graphify согласно установленным инструкциям.
- Определять все компоненты, которые могут быть затронуты изменением.
- Не изменять функциональность, не относящуюся к поставленной задаче.
- Не выполнять незапрошенный рефакторинг.
- Не дублировать существующую бизнес-логику.
- Переиспользовать существующие сервисы, функции и компоненты.
- Соблюдать текущую архитектуру и стиль проекта.
- Не добавлять новые зависимости без технического обоснования.
- Не использовать временные заглушки вместо полноценной реализации.
- Не оставлять незавершённые TODO вместо требуемой функциональности.
- Не скрывать ошибки посредством необоснованного перехвата исключений.
- Не хардкодить параметры, которые должны управляться через конфигурацию или административную панель.

## 3. Task Execution Workflow

Для каждой значимой задачи соблюдать последовательность:

1. Изучить требования пользователя.
2. Проверить актуальность графа Graphify.
3. Проанализировать архитектуру и зависимости.
4. Определить затрагиваемые файлы и компоненты.
5. Сформировать технический план.
6. Проверить возможные пограничные сценарии.
7. Реализовать изменения.
8. Добавить или обновить тесты.
9. Запустить проверки.
10. Провести самостоятельное ревью изменений.
11. Обновить граф Graphify.
12. Выполнить commit и push.

13. Предоставить итоговый отчёт.


Не приступать к масштабным архитектурным изменениям при наличии критических неоднозначностей в требованиях.

Для небольших исправлений допускается сокращённый процесс без избыточной документации.

## 4. Architecture and Code Quality

- Разделять бизнес-логику, Telegram-хендлеры, работу с базой данных и внешними API.
- Не размещать сложную бизнес-логику непосредственно в хендлерах.
- Использовать существующие сервисные слои и репозитории, если они предусмотрены архитектурой.
- Избегать циклических импортов.
- Соблюдать принцип единственной ответственности.
- Не создавать чрезмерно сложные абстракции без необходимости.
- Использовать аннотации типов для нового кода.
- Соблюдать совместимость с используемой версией Python.
- Не выполнять блокирующие операции внутри асинхронных обработчиков без соответствующего механизма выполнения.
- Обеспечивать корректную обработку исключений внешних сервисов.
- Сохранять обратную совместимость существующей функциональности.

## 5. Database and Migrations

- Каждое изменение структуры базы данных должно сопровождаться миграцией.
- Использовать существующий механизм миграций проекта.
- Если механизм миграций отсутствует, не внедрять новый без обоснования и согласования.
- Не удалять существующие данные.
- Не пересоздавать production-базу данных.
- Не выполнять деструктивные миграции без явного согласования.
- Обеспечивать сохранность данных при перезапуске контейнеров.
- Использовать транзакции для связанных операций.
- Обеспечивать атомарность критических проверок и изменений.
- Не полагаться исключительно на проверки в Python при наличии риска конкурентных операций.
- Использовать ограничения базы данных там, где это необходимо для обеспечения целостности.
- Учитывать особенности SQLite при параллельной записи.
- Не допускать потери существующих заказов, оплат и приобретённых протоколов.

## 6. Payment System and YooKassa

Платёжная система является критическим компонентом проекта.

Обязательные требования:

- Стоимость заказа должна определяться на backend.
- Не доверять стоимости, переданной пользователем.
- Сумма оплаты должна соответствовать сохранённой сумме заказа.
- Изменение цены товара не должно изменять сумму ранее созданного заказа.
- Подтверждать успешность платежа через доверенный механизм YooKassa.
- Проверять идентификатор платежа, сумму, валюту и соответствие заказу.
- Не считать переход по return URL подтверждением оплаты.
- Обеспечивать идемпотентность обработки платежей.
- Использовать ключи идемпотентности при создании платежей.
- Повторное получение уведомления об оплате не должно приводить к повторной обработке заказа.
- Учитывать конкурентное выполнение обработчиков.
- Не допускать пересекающихся активных заказов на отдельные протоколы и полный комплект.
- Проверки пересечения заказов должны выполняться атомарно.
- Не выдавать оплачиваемые материалы до подтверждения платежа.
- Не изменять существующую платёжную интеграцию без необходимости, связанной с поставленной задачей.
- Не использовать float для денежных расчётов.
- Не записывать платёжные секреты в логи.

## 7. Product and Protocol Management

Поддерживаемые продукты:

- BACK PROTOCOL.
- DELTS PROTOCOL.
- ARMS PROTOCOL.
- Полный комплект протоколов.

Правила:

- Цены и материалы должны управляться через существующую административную панель.
- Не хардкодить цены в пользовательских хендлерах.
- Полный комплект должен корректно учитывать права на входящие в него протоколы.
- Не допускать повторного приобретения уже доступного пользователю протокола, если это противоречит действующим бизнес-правилам.
- Проверять наличие необходимых материалов перед их отправкой.
- Не допускать потери доступа к ранее приобретённым материалам при обновлении приложения.
- Не смешивать идентификаторы товаров, заказов и платежей.
- Сохранять единый источник истины для прав пользователя на приобретённые продукты.

## 8. Material Delivery

- Выдавать материалы только после подтверждённой оплаты или другого явно предусмотренного основания.
- Защищать выдачу от параллельного выполнения.
- Не допускать неконтролируемой повторной отправки материалов.
- Учитывать возможность частичной ошибки при отправке нескольких файлов.
- Предусматривать безопасное восстановление после сбоя.
- Не считать материалы успешно выданными до подтверждения необходимых операций.
- Не предоставлять неоплатившим пользователям доступ к закрытым материалам.
- Не размещать коммерческие материалы в публичных каталогах репозитория.
- Не изменять существующий механизм выдачи без проверки связанных компонентов.

## 9. Telegram Group Access

- Доступ к закрытым группам предоставляется только пользователям с соответствующими правами.
- Проверять права на основании сохранённых данных о приобретённых протоколах.
- Не доверять callback_data как подтверждению права доступа.
- Проверять Telegram ID пользователя.
- Не предоставлять доступ к группам, не соответствующим приобретённому продукту.
- Полный комплект должен предоставлять доступ согласно действующим бизнес-правилам.
- Не раскрывать постоянные пригласительные ссылки неоплатившим пользователям.
- Корректно обрабатывать заявки на вступление.
- Учитывать ограничения Telegram Bot API.
- Не удалять и не блокировать пользователей без предусмотренного бизнес-логикой основания.

## 10. Background Tasks and Reminders

- Фоновые задачи должны корректно переживать перезапуск приложения, если их выполнение требует сохранения состояния.
- Не допускать неконтролируемого дублирования задач.
- Не создавать несколько одинаковых напоминаний для одного события.
- Перед отправкой напоминания повторно проверять актуальность состояния заказа.
- Не отправлять напоминание о покупке уже приобретённого продукта.
- Корректно обрабатывать отменённые и завершённые заказы.
- Не блокировать основной цикл Telegram-бота.
- Обрабатывать временные ошибки внешних API.
- Учитывать ограничения Telegram на частоту отправки сообщений.
- Не допускать бесконечных повторных попыток без ограничений.

## 11. Telegram UI and User Experience

- Сохранять существующий визуальный стиль SHURA.FITS.
- Не изменять тексты, кнопки, эмодзи и порядок меню без соответствующей задачи.
- Использовать существующие механизмы формирования клавиатур.
- Соблюдать установленные цвета кнопок.
- Сохранять настроенные custom emoji ID.
- Не создавать дублирующиеся кнопки.
- Обеспечивать корректную навигацию между разделами.
- Проверять обработку устаревших callback-кнопок.
- Не показывать пользователю внутренние ошибки приложения.
- Сохранять действующие ссылки на пользовательское соглашение и обработку персональных данных.
- Получать конфигурируемые ссылки из существующей конфигурации.

## 12. Admin Panel

- Проверять административные права на уровне обработчиков.
- Не полагаться только на скрытие административных кнопок.
- Поддерживать существующий механизм нескольких администраторов.
- Проверять корректность вводимых цен и параметров.
- Не допускать сохранения некорректных конфигураций.
- Не раскрывать секреты приложения через административную панель.
- Сохранять изменения настроек после перезапуска.
- Не изменять существующие административные возможности вне поставленной задачи.

## 13. Security and Configuration

- Все секреты должны храниться вне исходного кода.
- Не коммитить .env.
- Не коммитить токены Telegram.
- Не коммитить ключи YooKassa.
- Не коммитить production-базы данных.
- Не коммитить персональные данные пользователей.
- Не коммитить коммерческие материалы протоколов.
- Не выводить секреты в терминал, логи и итоговые отчёты.
- Не передавать секреты сторонним сервисам.
- Проверять пользовательский ввод.
- Использовать параметризованные SQL-запросы.
- Проверять авторизацию при каждом защищённом действии.
- Не ослаблять существующие механизмы безопасности ради упрощения реализации.
- При добавлении переменных окружения обновлять .env.example без реальных значений.

## 14. Testing Requirements

Каждое значимое изменение должно сопровождаться соответствующими тестами.

Особое внимание уделять следующим сценариям:

- Создание заказа.
- Успешная и неуспешная оплата.
- Повторное уведомление об оплате.
- Несоответствие суммы платежа.
- Параллельное создание заказов.
- Пересечение отдельного протокола и полного комплекта.
- Повторная выдача материалов.
- Частичная ошибка отправки материалов.
- Доступ оплатившего пользователя к группе.
- Попытка доступа неоплатившего пользователя.
- Отмена неактуального напоминания.
- Проверка административных прав.
- Сохранность данных после перезапуска.

Запрещается использовать production-токены, реальные платежи и production-базу данных при автоматическом тестировании.

Не удалять и не ослаблять существующие тесты ради успешного прохождения проверок.

Не заявлять об успешном прохождении тестов, если они фактически не запускались.

## 15. Graphify Integration

Существующий автоматически созданный раздел Graphify является основным источником инструкций по работе с графом.

Дополнительные требования:

- Не удалять автоматически созданный раздел Graphify.
- Использовать граф при анализе зависимостей.
- Проверять критические выводы графа по исходному коду.
- Не считать граф заменой тестирования и ревью.
- Обновлять граф после изменений исходного кода согласно установленным инструкциям.
- Проверять актуальность графа перед архитектурными изменениями.
- Исключать секреты, пользовательские данные, базы данных и коммерческие материалы из индексации.
- Не подключать Graphify Cloud без явного разрешения пользователя.
- Не добавлять Graphify в runtime-зависимости приложения.
- Не включать Graphify и его локальные артефакты в production Docker-образ.
- Не менять политику хранения графа в Git без согласования.
- Не отключать существующие Graphify hooks без обоснования.

## 16. Docker and Deployment

- Сохранять совместимость с существующим Docker Compose.
- Не изменять production-конфигурацию без необходимости.
- Не удалять Docker volumes.
- Не выполнять docker compose down -v.
- Не пересоздавать базу данных при обновлении контейнеров.
- Не запускать параллельно несколько экземпляров бота с одним токеном и polling.
- Не выполнять автоматический деплой на production без явного запроса.
- При необходимости предоставлять точные команды обновления и перезапуска контейнеров.
- Учитывать существующие механизмы постоянного хранения данных.

## 17. Git Workflow

- Перед началом работы проверять git status.
- Проверять текущую ветку.
- Не перезаписывать незакоммиченные изменения пользователя.
- Не использовать git reset --hard без разрешения.
- Не использовать force push без разрешения.
- Не изменять историю существующих коммитов.
- Проверять итоговый git diff.
- Добавлять в коммит только относящиеся к задаче изменения.
- Проверять отсутствие секретов перед коммитом.
- Использовать информативные сообщения коммитов.
- После успешной реализации, тестирования и обновления графа выполнять commit и push в текущую согласованную ветку.
- Не скрывать ошибки commit или push.
- При наличии критических ошибок тестирования не представлять задачу как завершённую.

## 18. Definition of Done

Задача считается завершённой, когда:

- Все требования пользователя реализованы.
- Существующая функциональность не нарушена.
- Проверены связанные компоненты.
- Учтены пограничные сценарии.
- Добавлены необходимые миграции.
- Добавлены или обновлены тесты.
- Выполнены доступные автоматические проверки.
- Проведено самостоятельное ревью.
- Граф Graphify актуализирован.
- Секреты и пользовательские данные не попали в Git.
- Выполнены commit и push.
- Подготовлен итоговый отчёт.

## 19. Final Report

После каждой задачи предоставлять краткий структурированный отчёт на русском языке:

- Что реализовано.
- Какие файлы изменены.
- Какие архитектурные решения приняты.
- Какие миграции добавлены.
- Какие тесты выполнены и их результаты.
- Статус обновления Graphify.
- Обнаруженные ограничения и потенциальные риски.
- Хеш коммита.
- Статус push.
- Команды для обновления production при необходимости.

Не заявлять о выполнении действий, которые фактически не были выполнены.

---

# Требования к выполнению текущей задачи

1. Изучить фактическую архитектуру Welcomebot.
2. Дополнить существующий AGENTS.md приведёнными правилами на английском языке.
3. Сохранить автоматически созданный раздел Graphify полностью без изменений.
4. Добавить карту фактической структуры проекта с описанием ответственности основных модулей.
5. Указать реальные команды запуска, тестирования и миграций.
6. Устранить возможные противоречия между добавляемыми правилами и существующими инструкциями.
7. Проверить отсутствие секретов в документации.
8. Не изменять исходный код приложения.
9. Не изменять бизнес-логику.
10. Не изменять базу данных.
11. Не изменять production-окружение.
12. Выполнить commit и push.

# Persistent Agent Instructions (English)

The existing `## graphify` section above is authoritative and must be kept
verbatim. These sections extend it with the project-specific operating rules.

## 1. Project Overview

Welcomebot is a commercial Telegram bot for the SHURA.FITS project. It sells
authored training protocols, delivers paid materials, and manages access to
private Telegram groups.

The current repository provides:

- Telegram Bot API integration through `aiogram` 3.x.
- Individual products: BACK PROTOCOL, DELTS PROTOCOL, and ARMS PROTOCOL.
- A full bundle product covering the individual protocols.
- YooKassa payment creation and payment-status verification.
- Persistent material delivery with redelivery support.
- Private-group access and join-request handling.
- An administrator panel for protocol materials and prices.
- Persistent abandoned-purchase reminders with a single polling worker.
- SQLite storage for products, orders, purchases, deliveries, invite links,
  and reminder state.

Technology and runtime facts observed in the repository:

- Python 3.12 is the container runtime.
- `aiogram`, `python-dotenv`, and `yookassa` are the application dependencies
  declared in `requirements.txt`.
- `asyncio` is used for orchestration; blocking SQLite and SDK calls are moved
  to worker threads where needed.
- SQLite files are stored under the configured `DATA_DIR` (normally `/app/data`)
  and are mounted by the Compose volume.
- `bot.py` is the executable entry point and starts Telegram polling.
- `compose.yaml` defines the `bot` service and the persistent `welcomebot_data`
  volume.
- There is no standalone migration directory or migration CLI. The current
  schema is initialized and compatibility-adjusted by the existing
  `initialize_protocol_storage()` and `initialize_payment_storage()` routines.

### Repository responsibility map

- `bot.py`: application entry point, router registration, startup checks, and
  lifecycle management for payment and reminder workers.
- `config.py`: environment loading, paths, Telegram/YooKassa configuration,
  group identifiers, legal links, and reminder settings.
- `handlers/user.py`: user-facing protocol selection, purchase flow, payment
  confirmation navigation, material redelivery, and reminder consent actions.
- `handlers/admin.py`: administrator authorization, price editing, material
  upload sessions, previews, and protocol-management callbacks.
- `handlers/group_access.py` and `handlers/join_request.py`: Telegram group
  callbacks and join-request handling.
- `keyboards.py`: shared inline keyboard builders and callback contracts.
- `service/payment.py`: `PaymentService`, YooKassa calls, idempotent order
  continuation, payment verification, delivery orchestration, and recovery.
- `service/payment_storage.py`: SQLite persistence for payment orders,
  protocol purchases, material deliveries, and group invite links.
- `service/protocol_storage.py`: SQLite persistence for protocol products,
  prices, material snapshots, and material file identities.
- `service/protocol_materials.py`: material normalization, identity resolution,
  bundle deduplication, and Telegram material sending.
- `service/group_access.py`: purchase-derived group mapping, invite-link
  creation/reuse, and Telegram permission checks.
- `service/scheduled_messages.py` and
  `service/scheduled_messages_storage.py`: the persistent reminder poller,
  consent state, scheduling, claiming, cancellation, and delivery outcomes.
- `service/file_storage.py` and `service/subscription.py`: legacy guide-file
  persistence/migration and channel-subscription checks.
- `tests/`: `unittest` coverage for administration, payments, group access,
  material delivery/deduplication, and scheduled reminders.
- `data/`, `media/`, `storage.json`, SQLite files, and other runtime artifacts
  are local or deployment data and must not be treated as source modules.

## 2. General Development Rules

- Read the user's requirements and inspect the existing architecture before
  implementing a change.
- Use the current Graphify instructions and the current local graph for
  architecture and dependency analysis.
- Identify all components that can be affected by a change before editing.
- Keep changes limited to the requested behavior; do not perform unrelated
  refactors.
- Reuse existing services, repositories, handlers, and keyboard builders.
- Do not duplicate business rules already implemented elsewhere.
- Follow the current module boundaries, naming, and asynchronous style.
- Do not add application dependencies without a documented technical reason.
- Do not leave temporary stubs or unfinished TODOs in place of required work.
- Do not hide failures with broad or unjustified exception handling.
- Keep configurable values in configuration or the existing administration
  flow instead of hardcoding them in handlers.

## 3. Task Execution Workflow

For a significant task, follow this order:

1. Read the requirements and inspect the working tree.
2. Check that the Graphify graph is present and current.
3. Analyze the relevant architecture, dependencies, and data flow.
4. List the files and components that may be affected.
5. Make a concise technical plan.
6. Review boundary cases, concurrency, persistence, and failure behavior.
7. Implement the smallest complete change.
8. Add or update focused tests.
9. Run the available checks and the full test suite when practical.
10. Review the final diff, secrets, and generated artifacts.
11. Run `graphify update .` after source-code changes and verify the result;
    hook registration alone is not evidence that the graph was updated.
12. Commit and push only the intended changes when requested and safe.
13. Provide a concise final report in Russian.

For a small, localized fix, the workflow may be shortened, but architecture,
tests, diff review, and truthful reporting remain mandatory.

## 4. Architecture and Code Quality

- Keep business logic, Telegram handlers, persistence, and external API calls
  in their existing layers.
- Do not move complex business logic into Telegram handlers when a service
  layer already exists.
- Avoid cyclic imports and preserve the current import direction.
- Prefer single-responsibility functions and moderate abstractions.
- Add type annotations to new code where they improve clarity.
- Remain compatible with Python 3.12 and the declared dependency versions.
- Do not perform blocking I/O directly in asynchronous handlers; use the
  existing thread/offloading patterns.
- Handle external-service failures explicitly and preserve safe state.
- Maintain backward compatibility for stored orders, purchases, callbacks,
  and user access.

## 5. Database and Migrations

- Treat SQLite as persistent application data, not disposable test output.
- Use the existing initialization and compatibility logic for schema changes;
  do not introduce a new migration framework without explicit authorization.
- Never delete existing production data or recreate the production database.
- Use transactions for related reads and writes and make critical checks
  atomic.
- Prefer SQLite constraints and indexes for invariants that must hold under
  concurrency instead of relying only on Python checks.
- Account for SQLite's serialized write behavior and busy-timeout limits.
- Preserve existing orders, payments, purchased protocols, delivery state, and
  invite links across restarts.
- There is currently no standalone migration command. Schema setup runs from
  `initialize_protocol_storage()` and `initialize_payment_storage()` during
  application startup; tests use isolated temporary databases.

## 6. Payment System and YooKassa

The payment path is critical and is centered on `PaymentService` plus
`service/payment_storage.py`.

- Determine order prices on the backend; never trust a user-supplied amount.
- Keep the amount snapshot of an existing order stable when product prices
  change.
- Verify the YooKassa payment identifier, amount, currency, metadata, and
  buyer/order identity before granting access.
- Do not treat a Telegram return URL visit as payment confirmation.
- Use the existing idempotency keys and safe order-reuse behavior.
- Repeated provider notifications or status checks must not redeliver or
  re-grant a purchase.
- Keep overlapping active orders for an individual protocol and the full
  bundle disallowed through the existing atomic checks.
- Never create a new payment merely to inspect an existing payment status.
- Do not deliver paid materials before trusted payment confirmation.
- Do not change the YooKassa integration unless the requested task requires it.
- Use integer/decimal-safe monetary representations, never binary floats.
- Never log Telegram tokens, YooKassa secrets, payment credentials, or full
  sensitive provider payloads.

## 7. Product and Protocol Management

The supported products are BACK PROTOCOL, DELTS PROTOCOL, ARMS PROTOCOL, and
the full bundle.

- Manage prices and materials through the existing administrator flow.
- Do not hardcode product prices in user handlers.
- Keep bundle access consistent with its individual protocols.
- Do not grant a second purchase when current business rules say the user
  already owns the product.
- Check that required materials exist before payment creation or delivery.
- Preserve access to already purchased materials after application restarts.
- Keep product codes, order IDs, payment IDs, and Telegram IDs distinct.
- Use persisted purchase records as the source of truth for user entitlements.

## 8. Material Delivery

- Deliver materials only after confirmed payment or another explicit existing
  authorization path, such as an allowed redelivery.
- Keep delivery state and locking in the existing payment/delivery services.
- Avoid uncontrolled duplicate sends and preserve the undelivered suffix on
  partial failures.
- Handle partial Telegram failures safely and make recovery observable.
- Do not mark a delivery complete before the required operations succeed.
- Never expose commercial protocol materials in public repository directories.
- Do not alter the delivery pipeline without checking payment, storage, and
  group-access callers together.

## 9. Telegram Group Access

- Grant private-group access only from persisted purchase entitlements.
- Verify the Telegram user ID and the protocol-to-group mapping on every
  protected action.
- Treat callback data and forwarded invite links as navigation data, not proof
  of entitlement.
- Never expose permanent invite links to users without the matching purchase.
- Ensure the full bundle grants only the access allowed by current business
  rules, and an individual purchase grants only its own group access.
- Handle join requests and Telegram API limitations without bypassing checks.
- Do not remove or block users unless existing business logic explicitly calls
  for it.

## 10. Background Tasks and Reminders

- Persist background-task state when it must survive a process restart.
- Keep one controlled polling worker and prevent duplicate active jobs.
- Do not create multiple reminders for the same user/event.
- Recheck consent, product availability, purchase access, and current payment
  status immediately before sending a reminder.
- Do not remind users about already purchased products.
- Treat canceled, unresolved, and completed orders according to their explicit
  state; do not turn uncertainty into a send.
- Never block the main Telegram polling loop with a per-user sleep.
- Bound retries and suppress automatic retries when an external send outcome is
  uncertain.
- Respect Telegram rate limits and preserve the persisted cooldown invariant.

## 11. Telegram UI and User Experience

- Preserve the SHURA.FITS visual style, existing copy, emoji, menu order, and
  callback contracts unless the task explicitly changes them.
- Reuse the keyboard builders in `keyboards.py` and preserve configured
  button styles and custom emoji IDs.
- Do not add duplicate consent or payment buttons.
- Keep navigation from product cards, payment confirmation, redelivery, and
  group menus coherent.
- Handle stale callbacks safely and show users a useful, non-internal error.
- Preserve the existing legal links and obtain configurable links from
  `config.py`.

## 12. Admin Panel

- Enforce administrator authorization in handlers; hidden buttons are not an
  authorization mechanism.
- Preserve the existing multiple-admin configuration.
- Validate prices, protocol codes, upload sessions, and material parameters
  before persistence.
- Do not expose secrets or unrestricted database controls through the panel.
- Preserve admin changes after restart and do not remove unrelated admin
  capabilities.

## 13. Security and Configuration

- Keep all secrets outside source code and do not commit `.env` files,
  Telegram tokens, YooKassa keys, production databases, personal data, or
  commercial materials.
- Do not print secrets in commands, logs, test output, or final reports.
- Validate user input and use parameterized SQL.
- Recheck authorization at every protected action.
- Do not weaken security controls to simplify an implementation.
- When adding an environment variable, document only a safe placeholder in
  `.env.example`; never add a real value.
- Keep `.gitignore` and `.dockerignore` aligned so secrets, runtime data,
  caches, logs, virtual environments, temporary files, and Graphify outputs
  cannot enter GitHub or the Docker build context.

## 14. Testing Requirements

Every significant change must include focused regression coverage. Exercise,
as applicable:

- order creation, successful/canceled/unknown payment states, and repeated
  provider notifications;
- amount, currency, identity, and overlapping-order validation;
- material redelivery, partial delivery failure, and duplicate protection;
- purchased and unpaid group-access decisions;
- reminder cancellation, restart recovery, consent, cooldown, and concurrency;
- administrative authorization and persisted price/material changes;
- persistence across a restart.

Tests must use mocks and temporary databases. Never use production tokens,
real payments, production databases, user data, or commercial materials.
Never delete or weaken an existing test merely to make a suite pass, and never
claim a check passed unless it actually ran.

## 15. Graphify Integration

- Before architectural or dependency analysis, use the current local
  `graphify-out/graph.json` when it exists; use Graphify's terse structural
  lookups or scoped queries before broad raw searches.
- Keep the existing `## graphify` section above unchanged and follow its
  exclusion and traversal rules.
- Verify important graph findings against the pointed source lines and tests;
  the graph is not a substitute for review or testing.
- Run `graphify update .` after source changes and inspect its result. A Git
  hook, if one is installed, is only a convenience and is not proof that the
  graph is current.
- Keep secrets, user data, SQLite files, downloaded protocol materials,
  virtual environments, caches, logs, `.git`, temporary files, and local
  Graphify working artifacts excluded from indexing.
- Do not use Graphify Cloud unless the user explicitly requests it.
- Do not add Graphify to application runtime dependencies or production Docker
  images.
- Do not change the repository's Graphify storage policy or disable hooks
  without an explicit reason.

## 16. Docker and Deployment

- Preserve the existing Dockerfile, Compose service, and persistent data
  volume unless the task explicitly requires a deployment change.
- Do not remove Docker volumes or run `docker compose down -v`.
- Do not recreate the database while updating containers.
- Do not run multiple polling instances with the same Telegram bot token.
- Do not deploy to production automatically without an explicit request.
- Keep Graphify, agent tooling, secrets, local databases, caches, logs, and
  protocol materials out of the Docker build context.
- The normal deployment entry point is `python bot.py`; the Compose entry point
  is `docker compose up --build` with secrets supplied through the environment.

## 17. Git Workflow

- Check `git status` and the current branch before editing.
- Preserve unrelated uncommitted user changes and do not use
  `git reset --hard`, force push, or history rewriting without permission.
- Review the complete diff and check for secrets before committing.
- Add only files belonging to the requested task.
- Use an informative commit message and report commit/push failures honestly.
- Push only after implementation, tests, Graphify validation, and diff review
  are complete and the target branch is clear.

## 18. Definition of Done

A task is complete only when the requested behavior is implemented, related
components and edge cases are checked, tests have run, the final diff contains
no secrets or unrelated changes, and the Graphify state is current when source
code changed. Required commits and pushes must have actually succeeded. No
production data, production environment, or unrelated business logic may have
been changed.

## 19. Final Report

After each task, provide a concise structured report in Russian containing:

- what was implemented;
- changed files and relevant architectural decisions;
- migrations, or an explicit statement that no migration command exists or
  was needed;
- tests and their real results;
- Graphify version, graph freshness/update status, and any integrity warnings;
- discovered limitations or risks;
- commit hash and push status;
- production update commands only when they are relevant and explicitly safe.

Do not claim actions that were not performed.

## Project Commands

The commands currently supported by this repository are:

```bash
# Local application
python bot.py

# Containerized application
docker compose up --build

# Full automated test suite
.venv/bin/python -m unittest discover -s tests -v

# Local architecture graph (code-only, no Graphify Cloud)
graphify extract . --code-only --force
graphify cluster-only . --no-label
graphify export html

# Incremental graph refresh after source changes
graphify update .
```

There is no separate migration command in this repository. Startup schema
initialization is performed by the existing storage initialization functions;
database schema changes must follow the database rules above.
