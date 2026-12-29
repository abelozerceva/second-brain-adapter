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
- **claude.ai**: «экспорт» из настроек веб-версии принёс память Claude (16 md-файлов,
  `~/brain/inbox/claude-memory-2026-12-29/`), а не чаты. Для памяти добавлен в скоуп
  компонент `claudememory2claude.py` (см. п. 3.3a). Верификация п. 2.4 по-прежнему ждёт
  настоящий архив с `conversations.json`. ChatGPT-экспорт у Анастасии ещё готовится.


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
