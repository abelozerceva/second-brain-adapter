# Second Brain Adapter — ТЗ на импорт чатов из Qwen / OpenCode / claude.ai

> Статус: утверждённый план (обсуждение 2026-12-29). Реализация ведётся в новом проекте
> `~/AI_Projects/second-brain-adapter`. **Шаг 0: скопировать этот файл в
> `~/AI_Projects/second-brain-adapter/PLAN.md`.**

## Ход реализации (журнал)

- **2026-12-29, шаги 0–2 — готово.** `opencode2claude.py` написан и прогнан.
  - Выгрузка: `~/brain/inbox-opencode/` — 70 файлов, 2,9 МБ (state: `~/brain/tools/state-opencode.json`).
  - **Поправка к п.2.3**: у `session` есть `parent_id` — 66 из 137 сессий дочерние (субагенты).
    Пропускаются по умолчанию (аналог `isSidechain` коннектора), флаг `--all` включает.
    Итог: 137 = 70 основных с user-репликами + 1 основная пустая + 66 субагентов.
  - Верификация: 2219/2219 assistant-реплик совпали с базой дословно; 598/598 user-реплик
    совпали с реконструкцией (склейка text-частей + чистка); `ClaudeCodeConnector` разобрал
    70/70 файлов в Record (title, project, location на месте). Идемпотентность: повторный
    прогон — 0 записей, mtime не трогается.
  - Технические заметки: `to_iso` мозга принимает epoch-секунды, в OpenCode миллисекунды —
    конвертер пишет ISO-строки сам; user-сообщения не имеют `path.cwd` — берётся
    `session.directory`; тексты двух сессий содержат U+2028/U+2029 — коннектор безопасен
    (читает файл по `\n`).
- **2026-12-29, шаг 3 — готово.** `qwen2chatgpt.py` написан и прогнан.
  - Выход: `~/brain/inbox/qwen-adapted-chatgpt-format.json` — 210 разговоров, 6,2 МБ
    (state: `~/brain/tools/state-qwen.json`). Верификация: у всех 210 в активной ветке
    есть user-реплики и непустые ответы; `conversation_to_record` настоящего коннектора
    разобрал 210/210 (title, updated_at, location на месте). Идемпотентность: повторный
    прогон — 0 изменившихся, mtime не трогается.
  - **Поправка к п.2.2**: несколько `answer`-фаз в одной реплике (22 шт.) — это
    варианты-регенерации одного ответа, а не куски текста; склейка задвоила бы контент —
    берём самый поздний по `timestamp` фазы. Каноничное дерево — `chat.history.messages`
    (dict) + `history.currentId`; `chat.currentId` всегда null, `chat.messages` —
    дублирующий список (не использовать). Archived-чатов в экспорте 0 (на будущее флаг
    `--skip-archived`). 16 assistant-реплик вовсе без `answer`-фазы — остаются узлами
    с `parts: []`, parent-цепочка active_branch не рвётся.
  - Технические заметки: входы — `inbox-raw/`, `inbox-raw/processed/` и `inbox/` сразу,
    версии одного чата склеиваются по max(updated_at, hash) — перенос оригинала в
    processed/ не «теряет» чаты; суммарно в активных ветках 0,36 МБ user + 3,0 МБ ответов
    (разница с 3,2 МБ п.2.2 — неактивные ветки и отброшенные варианты-регенерации).
- **claude.ai**: «экспорт» из настроек веб-версии принёс память Claude (16 md-файлов,
  `~/brain/inbox/claude-memory-2026-12-29/`), а не чаты. Для памяти добавлен в скоуп
  компонент `claudememory2claude.py` (см. п. 3.3a). Верификация п. 2.4 по-прежнему ждёт
  настоящий архив с `conversations.json`. ChatGPT-экспорт у Анастасии ещё готовится.
- **2026-12-29, шаг 4 (без реального экспорта — запрос отправлен, ждём) — готово, кроме п. 4.1.**
  Написаны `scan_claude_export.py` (сканер п. 4.1), `claudeweb2claude.py` (п. 3.3) и
  `claudememory2claude.py` (п. 3.3a); для прогона без архива — `make_claude_fixture.py`
  (синтетический zip по описанию п. 2.4 + крайние случаи).
  - `claudememory2claude.py` **прогнан на реальной памяти**: 16/16 файлов →
    `~/brain/inbox-claude-web/memory/<slug>.jsonl`, 28 КБ (state: `~/brain/tools/state-claudememory.json`).
    Верификация: `ClaudeCodeConnector` разобрал 16/16 (title из фронтматтера `name:`,
    project `~/brain/claude-memory` на месте). Фронтматтер `description:` → первая строка
    текста. У `topics/devices.md` в выгрузке два фронтматтера подряд — парсер склеивает,
    поздний ключ побеждает. Идемпотентность: повторный прогон — 0 записей. Хеш содержимого
    без mtime — копирование папки выгрузки не вызывает перезапись. external_id = slug
    относительного пути (юникодный) — стабилен между выгрузками памяти.
  - `claudeweb2claude.py` проверен на fixture: 3 из 4 чатов записаны в
    `inbox-claude-web/web/<uuid>.jsonl`; чат без user-реплик пропущен; склейка версий
    одного чата из двух файлов (побеждает свежий updated_at); text пуст → текст из
    text-блоков content, thinking/tool_use отброшены; `[Image #1]` вычищен правилами
    коннектора; sender system пропущен; `+03:00` → UTC Z; повторный прогон — 0 записей.
    Приманки (Qwen-json и zip с conversations.json в формате ChatGPT — реалистичный
    сосед в inbox-raw) пропущены проверкой looks_like_claude, не упав.
    Настоящий коннектор разобрал выход 3/3 (title, project `~/brain/claude-web`).
  - Маршрут выбран рекомендованный (п. 3.3): формат Claude Code, group-папка `web`,
    синтетический cwd `~/brain/claude-web`; запасной (формат ChatGPT) не нужен.
  - **Осталось, когда придёт экспорт**: `python3 scan_claude_export.py <zip>` → сверить
    вердикт с ТЗ → прогнать `claudeweb2claude.py` (входы `~/brain/inbox-raw` и `processed`
    по умолчанию). Сканер ищет новейший `*.zip`/`conversations*.json` в inbox-raw сам.
  - Напоминание (п. 3.7): чтобы мозг начал импорт, в `~/brain/config.json` включить
    `claude_code` и добавить `~/brain/inbox-claude-web` в roots (шаг 6).
- **2026-12-29, шаг 4 завершён — реальная выгрузка claude.ai, фильтр, память JSON.**
  - **Верификация п. 2.4 выполнена** на настоящем экспорте (`inbox-raw/claude-chats/`):
    все проверки сканера OK (37 чатов, 406 сообщений, ISO-времена, sender human/assistant).
    Новые поля против ТЗ: chat.`account`, chat.`summary` (резюме claude.ai),
    message.`attachments`/`files`/`parent_message_uuid`; блоки content: text, tool_use,
    tool_result, thinking, injected_prompt_block, image, document — конвертер берёт только
    text-поле и text-блоки, остальные игнорирует. Состав выгрузки шире ожидаемого:
    conversations.json + memories/ + projects/ + light_metadata-000/ + reflections/
    (последние два — мусор; см. S1/S2 ниже).
  - **Поправка: поиск источников рекурсивный** — выгрузка легла в подпапку `claude-chats/`,
    а конвертеры смотрели только верхний уровень кармана. rglob в scan_claude_export.py,
    claudeweb2claude.py, qwen2chatgpt.py; дефолтные входы упрощены (processed/ ищется сам).
  - **claudeweb2claude прогнан на реальных данных**: 37 файлов в `inbox-claude-web/web/`,
    910 КБ текста; `ClaudeCodeConnector` разобрал 37/37; идемпотентность — 0 записей.
  - **S1 принят: память из JSON** — `claudememory2claude.py` читает `memories/*.json`:
    `conversations_memory` → сессия `conversations-memory`, `project_memories` →
    `project_<uuid>` (title из projects/*.json — только справочник имён), `memory_files` →
    slug'и совпали с md-каналом, 16 сессий схлопнулись без дублей. Итог: 21 сессия,
    коннектор разобрал 21/21. **S2 отклонён**: инструкции проектов не импортируются.
  - **S3 принят: фильтр исключаемых чатов** (claude.ai + Qwen). `chats_picker.py` —
    локальная страница в браузере (чекбоксы «игнорировать», поиск, «Сохранить» пишет
    `~/brain/tools/{claude,qwen}-exclude.txt` и гасит сервер); в обоих конвертерах чатов
    `--exclude` + `--list`; исключённые файлы удаляются при следующем прогоне и
    возвращаются при исключении из списка. **Мотивация из кода мозга**: по-чатового
    удаления после импорта нет (`forget_files` чистит только file_state, purge — по
    проекту), поэтому фильтровать до шага 6.
  - **Правило мультичастей**: несколько zip экспорта распаковывать в РАЗНЫЕ подпапки
    (при распаковке в одну одинаково названные файлы перезаписались бы); число чатов
    сверять с `--list`/сканером. На текущей выгрузке подтверждено: 37 чатов = вся история
    (июль 2026 — сегодня, от создания аккаунта).
  - **PIPELINE.md** — человекочитаемое описание пайплайна в корне проекта.
- **2026-12-29, фаза 1 фильтра (S4/R8) — готово.** Чистка мозга + метки в пикере.
  - `brain_purge.py`: для конвертеров — `purge_from_brain(source, ids, locations)`
    (импорт `brain.db` как библиотеки, код мозга не меняется: `delete_records`
    records+FTS + почистить file_state по location); для человека — `--list`
    (импортированное по нашей зоне источников) и `delete <id…>` с показом и
    подтверждением (`--yes`).
  - Конвертеры claude/qwen: исключённые чаты вычищаются из мозга автоматически
    (в state пишется `purged`, в итогах — «из мозга удалено N»); при недоступном
    мозге — предупреждение, прогон не роняется.
  - Пикер: метки «новый» (нет в state конвертера), «в мозге» (external_id найден
    в базе), «исключён»; бейджи в списке, счётчик новых; открытие мозга — мягкое
    (без базы работает, метки «в мозге» просто нет).
  - Верификация end-to-end: тестовые записи вставлены в базу мозга →
    `--list` их видит → исключение фильтром в обоих конвертерах удалило записи
    (claude: «из мозга удалено 1»; qwen-запись вычищена, выход переписан без
    чата) → `delete` точечно удалил контрольную запись → повторное удаление
    корректно сообщает «совпадений нет». Файлы приёмников восстановлены
    (37 + 210).
- **2026-12-29, шаг 5 — готово.** `convert_imports.sh` (п. 3.4), `deploy.sh`,
  LaunchAgent (п. 3.5) — фон конвертации включён.
  - Оркестратор: нет флага `~/brain/tools/converter.enabled` → тихий выход 0;
    классификация НОВЫХ экспортов на верхнем уровне кармана (подпапки не трогает —
    их распаковывает человек по правилу мультичастей): `chat-export-*.json` → Qwen,
    а zip/json с `conversations(-N).json` различаются по содержимому первого чата —
    `uuid`+`chat_messages` → claude.ai, дерево `mapping` → ChatGPT. ChatGPT-экспорт
    оркестратор переносит в КОРЕНЬ `inbox/` (нативный `chatgpt_export`, конвертер
    не нужен); незнакомое остаётся в кармане с предупреждением, ничего не удаляется.
  - Конвертеры запускаются с дефолтными входами из папки, где лежит скрипт;
    после УСПЕШНОГО прогона qwen/claudeweb отработанные оригиналы переезжают в
    `inbox-raw/processed/` (коллизия имён → суффикс `-2`, `-3`…; при сбое конвертера
    оригинал остаётся в кармане). Поиск у конвертеров рекурсивный — перенос ничего
    не «теряет», проверено: прогон находит файл в `processed/`, выход не переписывается.
  - Статус: `~/brain/tools/state.json` — время/длительность/триггер, коды выходов и
    строки «итог:» каждого конвертера, перенесённое, предупреждения, ошибки,
    история последних 20 прогонов. Логи: `~/brain/tools/logs/convert-*.log`
    (хранить 20) + зеркало в `~/Library/Logs/brain-converters.log` (stdout launchd).
  - Пересечение прогонов исключено mkdir-замком `logs/.lock` (залипший сбрасывается
    после 2 ч; пропуск из-за замка пишется в `logs/skipped.log`).
  - Рабочий экземпляр — `~/brain/tools/` (п. 3), исходники — в репозитории;
    `deploy.sh` копирует комплект (4 конвертера + brain_purge + picker + сканер +
    оркестратор), state/логи/флаг не трогает. После правки конвертеров — прогон
    deploy.sh, иначе фон работает по старой копии.
  - LaunchAgent `com.anastasia.brain-converters.plist`: StartInterval 1800,
    Nice 10 + LowPriorityIO (по образцу `local.brain.sync`), `launchctl load`
    выполнен; проверка `launchctl kickstart` — прогон прошёл (trigger=timer).
  - Верификация: 3 ручных прогона + 1 через launchd — все конвертеры код 0,
    повторные прогоны не переписывают выходы; классификатор на fixture верно
    определил qwen/claude/chatgpt/unknown; chatgpt-zip уехал в корень `inbox/`
    (тестовый файл убран), unknown-zip остался с предупреждением; флаг выключен →
    тихий выход без лога; замок → пропуск с записью в skipped.log.
- **2026-12-29, шаг 6 — готово.** Источники включены, мозг импортировал 265 записей.
  - `~/brain/config.json`: `chatgpt_export.enabled: true`, `claude_code.enabled: true`
    + `roots: ["~/.claude/projects", "~/brain/inbox-opencode", "~/brain/inbox-claude-web"]`
    (п. 3.7; бэкап прежнего — `~/brain/config.json.bak-step6`). `~/.claude/projects` на
    машине не существует — коннектор молча пропускает (`is_dir()`), строка оставлена на будущее.
  - Первый `brain sync --no-summarize`: claude_code — новых 107 (70 opencode + 16 web +
    21 memory), chatgpt_export — новых 158 (после фильтра в qwen-файле 158 разговоров),
    ошибок 0. Повторный прогон: 0/0 — идемпотентность, база не растёт.
  - Верификация: все 158 chatgpt-записей с location `chatgpt:qwen-adapted-…json`;
    opencode-сессии привязаны к реальным проектам из cwd, claude-web — к синтетическим
    `~/brain/claude-web` (16) и `~/brain/claude-memory` (21). sync_state записан, FTS ищет.
    2 записи с крошечными телами — легитимные мини-сессии opencode («начнем?» без
    текстового ответа).
  - **Поправка к п. 2.1/3.7**: порог тишины берётся из ДЕФОЛТОВ мозга
    (`~/brain/brain/config.py` домёрдживается в пользовательский конфиг):
    `chatgpt_export` — 1 мин (автор считает архив статичным файлом — верно и для нашего
    qwen-артефакта), `claude_code` — 30 мин. Не 30 минут для всего, как в ТЗ; поведение
    корректное, отдельной правки не требует.
  - Очередь пересказа: 265 записей, модель glm-5.3-flash настроена; порции по
    `llm.batch_limit` пойдут фоновыми прогонами launchd (шаг 7, оценка из п. 7 ТЗ).
- **2026-12-29, шаг 7 — готово.** Очередь пересказа слита: 279/279 записей с карточками,
  ошибок 0. Модель glm-5.3-flash (coding-план z.ai), порции по `llm.batch_limit: 40`.
  - Расход по факту: 5,4 млн отправленных символов (тела до `max_input_chars: 60000` +
    системный промпт 4,7 тыс. симв.) ≈ 2,2–2,7 млн входных токенов — в пределах оценки п. 7.
  - Скорость: ~45 сек–2,6 мин на запись (крупные свежие — дольше), порция 40 ≈ 30–45 мин.
    Всего ~4 ч 24 м, из них 45 мин — ожидание завершения launchd-прогона.
  - Одноразовый драйвер `~/brain/tools/retell-drain.sh` (в комплект deploy.sh не входит):
    дождался текущего прогона `local.brain.sync`, выгрузил агента, погнал `brain summarize`
    подряд (без 15-минутных пауз launchd), вернул агента через trap EXIT. Лог:
    `~/brain/tools/logs/retell-drain.log`. Мотив: два параллельных пересказа берут одни и
    те же записи (выборка newest-first без смещения) — задвоение расхода; подтверждено
    пересечением со smoke-тестом (3 записи пересказаны дважды, записи целы).
  - Верификация: FTS находит пересказанные записи по смыслу; слой фактов — 462 кандидата
    в очереди (229 фактов подтверждено), сводка тем ушла на ближайшем регулярном sync.
    Одна ошибка (#20, connection reset) закрыта авто-повтором очереди. Дальше пересказ
    инкрементальный — фон справляется сам.
- **2026-12-30, шаг 8 — готово.** ImportBar.app — панель-пульт конвертации (п. 3.6),
  собрана по выкройке menubar мозга: `panel/` в репозитории (один `ImportBar.swift` +
  `Info.plist` + `build.sh`) → `xcrun swiftc -O` + ad-hoc codesign → `~/Applications/ImportBar.app`.
  - Меню: статус последнего прогона (из `state.json`: время/триггер/статус/длительность,
    построчно каждый конвертер с итогом в подсказке, переносы в processed/inbox,
    предупреждения и ошибки), «Конвертировать сейчас» (Process → `convert_imports.sh
    manual`), «Фон: вкл/выкл» (создаёт/удаляет `converter.enabled`), открыть папки
    (inbox-raw, inbox-opencode, inbox-claude-web, inbox), «Последний лог» (новейший
    `convert-*.log` в Console), «Запускать при входе», выход. Значок: ↻ во время прогона,
    ! при сбое последнего прогона.
  - **Поправка к п. 3.4**: ручной запуск (`manual`) больше не требует флага фона —
    иначе кнопка панели при выключенном фоне молча ничего не делала бы. Таймер launchd
    по-прежнему без флага выходит тихо. Проверено: `timer` без флага — тихий выход 0,
    `manual` без флага — полный прогон (4 конвертера, ok, trigger=manual в state.json);
    `deploy.sh` перекопировал оркестратор в рабочий экземпляр.
  - Панель не вносит новых гонок: ручной прогон и launchd-таймер разруливает mkdir-замок
    оркестратора; панель сама видит «прогон идёт» по замку `logs/.lock` (залипший старше
    2 ч игнорирует — как в скрипте), свою кнопку на время прогона гасит.
  - Автозапуск — через `SMAppService.mainApp` (включён при установке: `panel/build.sh
    --enable-login`; переключатель «Запускать при входе» в меню). Панель — только пульт,
    её перезапуск на фон не влияет.
  - Верификация: `ImportBar --dump` без интерфейса — на реальном `state.json` (ok-рендер),
    на синтетическом со сбоями/предупреждениями/переносами (✗/⚠︎-иконки, склонения),
    на отсутствующем файле («прогонов ещё не было»); приложение запущено и читает
    живой state.json; автозапуск: вкл. Осталось шаг 9 — MCP мозга в OpenCode.


## 1. Цель и принципы

Импортировать историю чатов из трёх источников в работающий «второй мозг»
(установка `~/brain`, репозиторий исходников `~/AI_Projects/modern-second-brain`):

1. **Qwen** — ручной экспорт JSON (`~/brain/inbox/chat-export-*.json`, 34 МБ, уже на месте).
2. **OpenCode** — живая база `~/.local/share/opencode/opencode.db` (SQLite, WAL).
3. **claude.ai** (веб) — ручной экспорт zip (появится позже).

### Жёсткие принципы

- **Ноль правок исходного кода проекта** `modern-second-brain` (чужой проект, MR пока не планируется).
  Реестр коннекторов зашит в `brain/connectors/__init__.py` (`ALL = {...}`) — поэтому мы не пишем
  коннектор, а **кормим существующие**: `chatgpt_export` и `claude_code`.
- Разрешённые правки: `~/brain/config.json` (пользовательские данные, не код), `~/Library/LaunchAgents/`,
  `~/brain/tools/` (наша папка), `~/AI_Projects/second-brain-adapter/` (исходники адаптера).
- **Детерминированный вывод**: стабильная сортировка → стабильные хэши тел → sync не считает
  записи «изменившимися» и не тратит токены пересказа повторно.
- **Идемпотентность + точечная перезапись**: файл переписывается только если содержимое изменилось
  (per-session/per-chat хеш в state-файле). Критично: sync импортирует файл лишь после 30 минут
  «тишины» (mtime), постоянная перезапись сделала бы импорт невозможным.
- **Маркировка происхождения — только через location** (имя файла/папки). Префиксы заголовков —
  отклонено (загрязняют заголовки и промпты пересказа).

## 2. Проверенные факты о форматах (разведка 2026-12-29)

### 2.1. Приёмники внутри мозга

**`brain/connectors/chatgpt_export.py`** (FileConnector):
- корень `~/brain/inbox/`, берёт `.zip` и `.json` **только в корне папки**;
- для `.json`: `_load` ждёт **голый JSON-список** разговоров (обёртка-словарь вернёт `[]` и файл
  молча пометится разобранным — поэтому конвертер обязан писать список);
- формат разговора: `mapping` (дерево узлов `{message, parent, children}`) + `current_node`;
  текст в `message.content.parts` с `content_type in (text, multimodal_text)`;
  роли `user`/`assistant`; разговор без реплик `user` пропускается;
- `Record(source="chatgpt", external_id=conversation_id, title, body=render_dialog,
  updated_at=update_time|create_time, location=f"chatgpt:{имя_файла}")`;
- zip-ветка ищет файл по регэкспу `(^|/)conversations(-\d+)?\.json$` — для голого `.json` не важна.

**`brain/connectors/claude_code.py`** (FileConnector):
- `files()` = `base.glob("*/*.jsonl")` — **ровно один уровень подпапок**;
- строки JSONL: `{"type": "user"|"assistant", "message": {"content": str|list}, "timestamp": iso,
  "cwd": path}`; опционально `custom-title`; отсев `isSidechain`/`isMeta` и служебных префиксов
  (SKIP_PREFIXES, DROP_BLOCKS `<system-reminder>` и т.п.);
- `Record(source="claude_code", external_id=имя_файла без расширения, project=home_relative(cwd),
  location=home_relative(path))` → **привязка к проектам в панели работает**.

**Синхронизация**: launchd гонит `brain sync` раз в 15 мин; файл перечитывается при изменившемся
mtime/размере **и после 30 мин тишины** (`idle_minutes: 30`); дедуп по хешу тела в `db.upsert`;
пересказ порциями (`llm.batch_limit: 40`, `max_input_chars: 60000`, `min_chars: 300`).
`db.upsert` обновляет `location` записи даже при неизменившемся хеше (`db.py:193–195`) —
позже можно переименовывать файлы/папки без повторных пересказов.

**Важно про текущий конфиг**: в `~/brain/config.json` сейчас **все источники выключены**
(`chatgpt_export.enabled: false`, `claude_code.enabled: false` и т.д.).

### 2.2. Qwen (проверено скриптом на реальном файле)

Файл: `~/brain/inbox/chat-export-1798533129824.json` (34 443 146 байт; 11,3 МБ логического JSON,
остальное — пробелы pretty-printing'а). Обёртка: `{"success": true, "request_id": ..., "data": [...]}`
— **210 чатов, 1791 сообщение**.

- Чат: `id` (uuid), `title`, `created_at`/`updated_at` (**epoch seconds**), `chat` →
  `history` → `messages` (**dict** по id сообщения) + `currentId` (аналог `current_node`);
  доп. поля: `archived`, `pinned`, `folder_id`, `models` (решить на этапе реализации: пропускаем
  `archived == true`?).
- Сообщение: `role` (`user`/`assistant`), `parentId`, `childrenIds` (то же дерево, что у ChatGPT),
  `content` (**пустой у 925 из 1791!**), `content_list`, `timestamp` (epoch seconds).
- **Текст ответов лежит в `content_list`** по фазам: `answer` (930 шт., 3,2 МБ),
  `thinking_summary` (477), `web_search` (104), `web_extractor` (37), `code_interpreter` (20),
  `bio` (6), `image_gen_tool` (1), `image_search` (1), None (3).
  Фаза `answer` совпадает с `content` лишь в **4 из 910** случаев.
- Правило извлечения: **user → `content`; assistant → склейка `content_list[phase == "answer"]`**.
  Фазы thinking/search/tool — отбросить (~6 МБ мусора).
- Полезный текст всего ~3,5 МБ (0,36 МБ user + 3,2 МБ answer).
- Разветвления: брать активную ветку от `currentId` вверх по `parentId` (по аналогии с
  `active_branch()` чатджипититовского коннектора).

### 2.3. OpenCode (проверено на живой машине)

- **Не JSONL, как у Claude Code, а единая SQLite**: `~/.local/share/opencode/opencode.db`
  (WAL, пишется на лету). Таблицы: `session` (137), `message` (8017), `part` (35 783);
  тексты — JSON-блобы в колонках `message.data` и `part.data`.
- `session`: `id`, `project_id`, `directory`, `title`, `time_created`/`time_updated` (ms epoch),
  `tokens_*`, `model`.
- `message.data`: `role` (`user`/`assistant`), `agent` (`build`/`plan`/...), `model`,
  `path.cwd`/`path.root` (у assistant), `tokens`, `time.created` (ms epoch).
- `part.data`: `type` (`text`/tool-типы/...) — **текст реплики только в частях `type == "text"`**,
  поле `text`; `time.start`/`end`.
- Открытие базы из конвертера: **read-only URI** `file:...?mode=ro` (не мешает живому WAL-писателю);
  альтернатива — копия db+wal во временную папку.
- Порядок сообщений: сортировать по `time_created, id` (индекс `message_session_time_created_id_idx`).

### 2.4. claude.ai (по памяти, ТРЕБУЕТ верификации на реальном экспорте)

Экспорт (Settings → Privacy → Export data) — zip с `conversations.json`: **плоский** список чатов,
сообщения — **плоский массив** `chat_messages` (НЕ дерево): `uuid`, `sender` (`human`/`assistant`),
`text` (+ блоки `content` с tool_use/thinking), `created_at`/`updated_at` — **ISO-строки**.
Шаг 4.1 плана: прогнать сканер структуры по реальному экспорту до написания конвертера.

## 3. Компоненты (исходники в `~/AI_Projects/second-brain-adapter/`, рабочий экземпляр — `~/brain/tools/`)

### 3.1. `qwen2chatgpt.py`
Вход: `~/brain/inbox/chat-export-*.json`. Выход: `~/brain/inbox/qwen-adapted-chatgpt-format.json`
— голый список разговоров в формате ChatGPT:
- `conversation_id` = `chat.id`, `title`, `create_time`/`update_time` (float epoch);
- `messages` → `mapping` (узлы `{message: {author: {role}, content: {content_type: "text",
  parts: [текст]}}, parent, children}`), `current_node` = `history.currentId`;
- извлечение текста — п.2.2; пустые ответы и чаты без user-реплик пропускать;
- сортировка всего детерминированная.

### 3.2. `opencode2claude.py`
Вход: `opencode.db` (mode=ro). Выход: `~/brain/inbox-opencode/<slug-проекта>/<session-id>.jsonl`
в формате Claude Code (п.2.1): строка на реплику, `type`/`message.content` (склейка text-частей),
`timestamp` (ISO из ms), `cwd`; slug проекта — из `path.cwd` (или `session.directory`);
файл пишется только при изменившемся хеше содержимого сессии.

### 3.3. `claudeweb2claude.py` (после верификации п.2.4)
Рекомендованный маршрут: **формат Claude Code** → `~/brain/inbox-claude-web/<group>/<session>.jsonl`
(честнее маркировка: источник «Claude Code», а не «ChatGPT»; group — фиксированная папка, например
`web`, либо синтетический cwd `claude-web` — решить на месте). Запасной маршрут: формат ChatGPT в
`~/brain/inbox/claude-web-adapted-chatgpt-format.json`. Вход: zip из кармана `~/brain/inbox-raw/`
(распаковка внутри скрипта).

### 3.3a. `claudememory2claude.py` (добавлено 2026-12-29)
Экспорт **памяти** claude.ai (не чатов!): папка с 16 markdown-файлами
(`profile.md`, `preferences.md`, `projects/`, `areas/`, `people/`, `topics/`).
Каждый файл → синтетическая «сессия» JSONL формата Claude Code →
`~/brain/inbox-claude-web/memory/<имя-файла>.jsonl`, `cwd = ~/brain/claude-memory`
(синтетический проект). Фронтматтер `name:`/`description:` → `customTitle`.
Маршрут тот же, что у коннектора `claude_code` — ноль правок мозга.


### 3.4. `convert_imports.sh` — оркестратор
- проверяет флаг `~/brain/tools/converter.enabled` (нет — выходим);
- забирает новые экспорты из кармана `~/brain/inbox-raw/` (Qwen `chat-export-*.json`,
  claude `*.zip`), отработанные оригиналы переносит в `inbox-raw/processed/`;
- запускает конвертеры, пишет статус в `~/brain/tools/state.json` (время, счётчики, ошибки)
  и лог в `~/brain/tools/logs/`.

### 3.5. LaunchAgent `~/Library/LaunchAgents/com.anastasia.brain-converters.plist`
`StartInterval = 1800` → `convert_imports.sh`. Фон работает независимо от панели и перезагрузок.

### 3.6. Панель **ImportBar.app** (Swift menubar, по выкройке `menubar/build.sh` проекта:
один `.swift` + `Info.plist` + `build.sh` → `xcrun swiftc -O ...` + ad-hoc codesign →
`~/Applications/ImportBar.app`; исходники — `~/AI_Projects/second-brain-adapter/panel/`)
- меню: **Статус** (читает `state.json`: последний прогон, счётчики), **«Конвертировать сейчас»**
  (Process → `convert_imports.sh`), **«Фон: вкл/выкл»** (создаёт/удаляет `converter.enabled`),
  **открыть папки** (`inbox-raw`, `inbox-opencode`, `inbox-claude-web`, `inbox`), **«Последний лог»**.
- launchd — планировщик, панель — пульт (через state/флаг-файлы); ручной и фоновый запуски
  идемпотентны и не конфликтуют.

### 3.7. Правки `~/brain/config.json` (пользовательские данные, не код)
```json
"chatgpt_export": { "enabled": true },
"claude_code": { "enabled": true,
                 "roots": ["~/.claude/projects", "~/brain/inbox-opencode", "~/brain/inbox-claude-web"] }
```
Опционально: `claude_code.idle_minutes` ниже 30 для ускорения импорта (компромисс: недописанный
разговор может импортироваться дважды — лишние токены пересказа).

### 3.8. MCP мозга в OpenCode
`~/.config/opencode/opencode.json`:
```json
{ "mcp": { "brain": { "type": "local",
                      "command": ["/Users/anastasiab/brain/bin/brain", "mcp"], "enabled": true } } }
```
(Аналог документированного `claude mcp add -s user brain -- ~/brain/bin/brain mcp`.)

## 4. Порядок внедрения

0. `mkdir ~/AI_Projects/second-brain-adapter`, скопировать этот план в `PLAN.md`, git init.
1. Каркас: `~/brain/tools/`, `~/brain/inbox-raw/` (+ `processed/`), перенести
   `chat-export-1798533129824.json` из `~/brain/inbox/` в `inbox-raw/` (сейчас он там мёртвый груз:
   коннектор вернул бы `[]` из-за обёртки).
2. `opencode2claude.py` → прогон → сверка: ~137 сессий, выборочная проверка содержимого.
3. `qwen2chatgpt.py` → прогон → сверка: 210 разговоров, у всех есть user-реплики, ответы не пустые.
4. Верификация формата claude.ai сканером → `claudeweb2claude.py`.
5. `convert_imports.sh` + state + лог + LaunchAgent (`launchctl load`).
6. Правки `config.json` → `brain sync` → сверка счётчиков new/changed, дедупа, маркировки location.
7. Пересказы: порциями по 40 (`batch_limit`), оценка **2,5–4 млн входных токенов** единоразово
   (~347 записей; кириллица ≈ 0,5–0,7 ток./символ; ~8–12 тыс. ток. на запись; 8–9 прогонов sync).
8. Сборка ImportBar.app + автозапуск.
9. MCP в `opencode.json` → проверка инструментов `overview`/`topic`/`search` из OpenCode.

## 5. Известные компромиссы и риски

- **Подписи источников**: Qwen → «ChatGPT», OpenCode и claude-web → «Claude Code». Цена нулевой
  правки кода; принята. Смягчение: location показывает происхождение (`chatgpt:qwen-adapted-…json`,
  `~/brain/inbox-opencode/…`, `~/brain/inbox-claude-web/…`); при появлении нативных коннекторов —
  чистый re-import через rescan, исходники не тронуты.
- Никогда не менять `external_id` (стабильность дедупа между повторными экспортами).
- Живая база OpenCode — только read-only; при ошибках блокировки — копия db+wal.
- Переписывать только изменившиеся файлы (иначе вечный mtime ломает idle-гейт sync).
- Настоящий экспорт ChatGPT (zip) в будущем спокойно уживётся с адаптированным Qwen: разные имена
  файлов, uuid не коллидируют, location различает.
