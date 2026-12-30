# Second Brain Adapter — как работает пайплайн

> Человекочитаемое описание передачи выгрузок в адаптер и записи результата
> во «второй мозг». Технические детали и журнал реализации — в `PLAN.md`.

## Суть в одном абзаце

Ручные выгрузки из нейросетей кладутся в карман `~/brain/inbox-raw/`. Конвертеры из
этого репозитория адаптируют их к форматам, которые «второй мозг» (`~/brain`) уже умеет
читать своими коннекторами (`chatgpt_export`, `claude_code`), и пишут результат в
папки-приёмники. Живые источники (OpenCode) конвертер читает напрямую. Код мозга не
меняется ни на строку.

## Схема

```
РУЧНЫЕ ВЫГРУЗКИ (кладёшь файл в карман)     ЖИВЫЕ ИСТОЧНИКИ (конвертер читает сам)
~/brain/inbox-raw/                          ~/.local/share/opencode/opencode.db
  ├─ chat-export-*.json   (Qwen)
  ├─ claude-chats/…       (claude.ai)
  └─ *.zip                (ChatGPT, будущее)
        │                                          │
        ▼                                          ▼
  КОНВЕРТЕРЫ (этот репозиторий; поиск источников рекурсивный)
  qwen2chatgpt.py · claudeweb2claude.py · claudememory2claude.py · opencode2claude.py
        │
        ▼
  ПРИЁМНИКИ (то, что читает мозг)
  ~/brain/inbox/qwen-adapted-chatgpt-format.json   ← формат ChatGPT (голый список)
  ~/brain/inbox-claude-web/web/<chat-uuid>.jsonl   ← формат Claude Code
  ~/brain/inbox-claude-web/memory/<slug>.jsonl     ← формат Claude Code
  ~/brain/inbox-opencode/<проект>/<сессия>.jsonl   ← формат Claude Code
        │
        ▼
  brain sync (launchd, каждые 15 мин; требует шаг 6 — включить источники в config.json)
  chatgpt_export: читает ТОЛЬКО корень ~/brain/inbox/ (.json — голый список, .zip с conversations(-N).json)
  claude_code:    roots: ~/.claude/projects, ~/brain/inbox-opencode, ~/brain/inbox-claude-web (glob */*.jsonl)
```

## По источникам

| Источник | Что делаю руками | Конвертер | Выход | Кто читает | В панели мозга |
|---|---|---|---|---|---|
| Qwen | JSON-экспорт → `inbox-raw/` | `qwen2chatgpt.py` | `inbox/qwen-adapted-chatgpt-format.json` | `chatgpt_export` | «ChatGPT», location `chatgpt:qwen-adapted-…` |
| claude.ai чаты | zip → распаковать в `inbox-raw/claude-chats/` | `claudeweb2claude.py` | `inbox-claude-web/web/<uuid>.jsonl` | `claude_code` | «Claude Code», проект `~/brain/claude-web` |
| claude.ai память (md) | папку `claude-memory-*` в карман или `inbox/` | `claudememory2claude.py` | `inbox-claude-web/memory/<slug>.jsonl` | `claude_code` | «Claude Code», проект `~/brain/claude-memory` |
| claude.ai память (JSON) | ничего — идёт вместе с чатами (`claude-chats/memories/*.json`) | тот же | те же + `conversations-memory`, `project_<uuid>` | `claude_code` | тот же проект |
| ChatGPT | zip → `inbox-raw/` | не нужен (нативный) | оркестратор перенесёт в корень `inbox/` | `chatgpt_export` | «ChatGPT» |
| OpenCode | ничего (база живая) | `opencode2claude.py` | `inbox-opencode/<slug>/<sid>.jsonl` | `claude_code` | «Claude Code», проект = cwd |

## Как убрать чат из импорта (фильтр исключений)

claude.ai и Qwen не дают удалять чаты перед экспортом, а мозг не умеет удалять записи
по-чатово после импорта (только по проекту целиком). Точка фильтрации — конвертер,
до записи в приёмник:

1. `python3 chats_picker.py` — откроется локальная страница в браузере: чаты claude.ai
   и Qwen с чекбоксами «игнорировать», поиском и «отметить/снять видимые».
   Кнопка «Сохранить» пишет `~/brain/tools/claude-exclude.txt` и
   `~/brain/tools/qwen-exclude.txt` и останавливает сервер.
2. Файлы исключений можно править и руками: uuid (префикс от 8 символов) или
   `t:подстрока заголовка`; строки с `#` — комментарии.
3. Обычный прогон конвертеров: исключённые чаты не пишутся, а их файлы от прошлых
   прогонов удаляются сами. Список — в state (`filtered`); `--list` показывает таблицу
   с отметками `[x]`.

Важно: фильтруйте до включения sync (шаг 6) или сразу при появлении новой выгрузки —
пока файл не дожил до импорта, исключение работает чисто.

## Фон: оркестратор и LaunchAgent (шаг 5)

Каждые 30 минут launchd (`com.anastasia.brain-converters`, StartInterval=1800)
запускает `~/brain/tools/convert_imports.sh` — оркестратор:

1. нет флага `~/brain/tools/converter.enabled` → тихий выход (фон выключен);
2. новые экспорты на ВЕРХНЕМ уровне кармана классифицируются: `chat-export-*.json`
   → Qwen; zip/json с чатами claude.ai (проверка по содержимому: `uuid` +
   `chat_messages`) → claude; с деревом `mapping` → ChatGPT — такой файл
   переносится в КОРЕНЬ `inbox/` (нативный коннектор, конвертер не нужен);
   незнакомое остаётся в кармане с предупреждением;
3. прогоняются все 4 конвертера (идемпотентность у каждого своя);
4. после успешного прогона отработанные оригиналы (Qwen-json, claude-зипы)
   переезжают в `inbox-raw/processed/` — при сбое остаются в кармане, видно что
   не обработано;
5. статус пишется в `~/brain/tools/state.json` (время, коды выходов, строки
   «итог:», предупреждения, история прогонов), подробный лог — в
   `~/brain/tools/logs/convert-*.log` (хранить 20, зеркало —
   `~/Library/Logs/brain-converters.log`).

Фон вкл/выкл: наличие файла `~/brain/tools/converter.enabled` (план — «Фон:
вкл/выкл» панели, шаг 8). Ручной прогон: `~/brain/tools/convert_imports.sh manual`
(замок не даст пересечься с фоновым). Скрипты в `~/brain/tools/` — рабочие
копии: после правки конвертеров в репозитории запускать `deploy.sh`, иначе фон
работает по старой версии.

## Правила работы с карманом

- Любая новая выгрузка → `~/brain/inbox-raw/`, подпапки допустимы (поиск рекурсивный).
- **Мультичастный экспорт (несколько zip) распаковывать каждую часть в СВОЮ подпапку** —
  при распаковке в одну папку одинаково названные файлы перезаписываются.
  После распаковки сверять число чатов с выводом `--list`/сканера.
- Оригинал не удалять, пока конвертация не сверена. Отработанное переносится в
  `inbox-raw/processed/` оркестратором (после успешного прогона конвертера);
  конвертеры сканируют карман рекурсивно, ничего не теряется.

## Гарантии

- **Идемпотентность**: файл переписывается только при изменившемся содержимом
  (sha256 в `~/brain/tools/state-*.json`); нетронутый mtime не ломает idle-гейт sync
  (фактические пороги — из дефолтов мозга: `claude_code` 30 мин, `chatgpt_export` 1 мин).
- **Дедуп**: мозг схлопывает одинаковый контент по хешу тела; `external_id`
  (uuid чата / id сессии / slug файла) никогда не меняется.
- **Детерминизм**: стабильная сортировка + `sort_keys` → повторный прогон даёт
  байт-в-байт тот же вывод.
- **Происхождение** записи видно по location; заголовки не загрязняются.
- **Мусор не проходит**: thinking/tool-фазы Qwen, thinking/tool_use/tool_result/
  injected_prompt_block/image/document блоки claude.ai, субагенты OpenCode,
  системные реплики — отбрасываются при конвертации.

## Компромисс подписей источников (принят, PLAN п.5)

Qwen → «ChatGPT», claude.ai-чаты/память и OpenCode → «Claude Code». Настоящее
происхождение видно по location. При появлении нативных коннекторов — чистый
re-import через rescan, исходники не тронуты.

## Состояние импортов (2026-12-29)

- OpenCode: 70 сессий в `inbox-opencode/` — готово.
- Qwen: 210 разговоров → `inbox/qwen-adapted-chatgpt-format.json` — готово.
- Память claude.ai: 21 сессия в `inbox-claude-web/memory/` (16 md + `conversations-memory`,
  `project_<uuid>` и project-файлы из JSON-выгрузки) — готово.
- claude.ai чаты: 37 файлов в `inbox-claude-web/web/` — готово (910 КБ текста).
- ChatGPT: экспорт готовится (нативный, без конвертера). Когда zip появится в
  кармане, оркестратор сам перенесёт его в корень `inbox/`.
- Шаг 5 (оркестратор + LaunchAgent) — готово: фон конвертации работает каждые
  30 минут, статус в `~/brain/tools/state.json`.
- Шаг 6 (включение источников) — готово: `chatgpt_export` и `claude_code` включены
  в `~/brain/config.json`, в roots добавлены `~/brain/inbox-opencode` и
  `~/brain/inbox-claude-web` (бэкап — `~/brain/config.json.bak-step6`). В мозге 265
  записей (chatgpt 158 + claude_code 107), location/проекты на месте, повторный
  sync — 0 записей. Пересказ 265 записей пойдёт фоновыми прогонами sync (шаг 7).
- Шаг 7 (пересказы) — готово: очередь слита за ~4 часа (279/279 записей с карточками,
  ошибок 0; ~2,2–2,7 млн входных токенов — в пределах оценки ТЗ). Дальше пересказ
  идёт сам фоновыми прогонами sync. Слой фактов: 462 кандидата на согласование.
- Шаг 8 (панель ImportBar.app) — готово: значок в строке меню — статус последнего
  прогона из `state.json`, «Конвертировать сейчас» (manual, работает и при выключенном
  фоне), «Фон: вкл/выкл» (флаг `converter.enabled`), папки приёмников, последний лог,
  автозапуск при входе (SMAppService). Источники — `panel/` в репозитории,
  установка — `panel/build.sh`.
- Осталось: шаг 9 — MCP мозга в `~/.config/opencode/opencode.json` и проверка
  инструментов `overview`/`topic`/`search` из OpenCode.
