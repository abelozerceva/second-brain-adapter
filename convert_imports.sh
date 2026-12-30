#!/bin/bash
# convert_imports.sh — оркестратор конвертеров «второго мозга» (PLAN.md §3.4, шаг 5).
#
# Кто запускает: LaunchAgent com.anastasia.brain-converters каждые 30 минут
# (~/Library/LaunchAgents/com.anastasia.brain-converters.plist, StartInterval=1800)
# и вручную: `convert_imports.sh manual` (позже — кнопка панели ImportBar, шаг 8).
# Рабочий экземпляр — ~/brain/tools/ (сюда же копируются конвертеры: deploy.sh);
# скрипт берёт конвертеры из той папки, где лежит сам.
#
# Что делает:
# 1. проверяет флаг ~/brain/tools/converter.enabled — нет файла и запуск таймерный →
#    тихий выход (фон выключен, ничем больше себя не выдаёт); ручной запуск
#    (панель ImportBar, терминал) выполняется всегда — это явное желание человека;
# 2. классифицирует НОВЫЕ экспорты в кармане ~/brain/inbox-raw/ (только верхний
#    уровень — подпапки пользователь распаковывает сам, правило мультичастей):
#      chat-export-*.json                  → Qwen;
#      *.zip / conversations(-N).json,     → claude.ai (внутри uuid+chat_messages);
#      *.zip / conversations(-N).json с    → ChatGPT (внутри mapping) — переносится
#        деревом mapping                     в КОРЕНЬ ~/brain/inbox/: нативный
#                                            коннектор chatgpt_export читает
#                                            только корень, конвертер не нужен;
#    незнакомое остаётся в кармане с предупреждением (ничего не удаляем);
# 3. запускает конвертеры: qwen2chatgpt, claudeweb2claude, claudememory2claude,
#    opencode2claude (все — с дефолтными входами, идемпотентные сами по себе);
# 4. после УСПЕШНОГО прогона соответствующего конвертера переносит отработанные
#    оригиналы (Qwen-json, claude-zip/json) в inbox-raw/processed/ — поиск у
#    конвертеров рекурсивный, так что перенос ничего не «теряет» (PIPELINE.md);
#    при сбое конвертера оригинал остаётся в кармане — видно, что не обработано;
# 5. пишет статус в ~/brain/tools/state.json (время, счётчики «итог:», коды
#    выхода, ошибки, история последних прогонов) и подробный лог в
#    ~/brain/tools/logs/convert-*.log (хранятся последние 20).
#
# Коды выхода: 0 — ок; 1 — сбой хотя бы одного конвертера.
# Пересечение прогонов исключено mkdir-замком (залипший сбрасывается после 2 ч).
set -u

TRIGGER="${1:-timer}"
case "$TRIGGER" in ""|*[!A-Za-z0-9_-]*) TRIGGER="timer" ;; esac

TOOLS="$HOME/brain/tools"
POCKET="$HOME/brain/inbox-raw"
PROCESSED="$POCKET/processed"
INBOX="$HOME/brain/inbox"
LOGS="$TOOLS/logs"
STATE="$TOOLS/state.json"
FLAG="$TOOLS/converter.enabled"
LOCK="$LOGS/.lock"
KEEP_LOGS=20
KEEP_HISTORY=20
LOCK_STALE_SEC=7200

# --- 1. флаг фона -----------------------------------------------------------
# Таймерный прогон launchd без фона выходит молча; ручной (manual) — работает всегда.
if [ "$TRIGGER" = "timer" ] && [ ! -f "$FLAG" ]; then
  exit 0
fi

mkdir -p "$LOGS" "$PROCESSED" "$INBOX" || exit 1

# --- python: системный, затем brew ------------------------------------------
PYBIN=""
for cand in /usr/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
  if [ -x "$cand" ]; then PYBIN="$cand"; break; fi
done
if [ -z "$PYBIN" ]; then PYBIN="$(command -v python3 || true)"; fi
if [ -z "$PYBIN" ]; then
  echo "convert_imports: python3 не найден" >&2
  exit 1
fi
export LANG="${LANG:-en_US.UTF-8}"

# --- замок от параллельных прогонов -----------------------------------------
acquire_lock() {
  mkdir "$LOCK" 2>/dev/null && return 0
  local age=0
  age=$(( $(date +%s) - $(stat -f %m "$LOCK" 2>/dev/null || echo 0) ))
  if [ "$age" -gt "$LOCK_STALE_SEC" ]; then
    echo "$(date '+%Y-%m-%d %H:%M:%S') сброс залипшего замка (age=${age}s)" >> "$LOGS/skipped.log"
    rm -rf "$LOCK"
    mkdir "$LOCK" 2>/dev/null && return 0
  fi
  return 1
}
if ! acquire_lock; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') пропуск: предыдущий прогон ещё идёт (trigger=$TRIGGER)" >> "$LOGS/skipped.log"
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

# --- лог: файл + зеркало в stdout (launchd пишет его в ~/Library/Logs) ------
LOGFILE="$LOGS/convert-$(date +%Y%m%d-%H%M%S)-$$.log"
exec > >(tee "$LOGFILE") 2>&1

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STARTED_ISO=$(date -u +%Y-%m-%dT%H:%M:%SZ)
echo "=== convert_imports $STARTED_ISO (trigger=$TRIGGER)"
echo "    src=$SRC python=$PYBIN"

declare -a QWEN_FILES CLAUDE_FILES MOVED_INBOX MOVED_PROCESSED LEFT_POCKET
declare -a WARNINGS FAILURES CONV_ITEMS
LAST_RC=0

# --- вспомогательные ---------------------------------------------------------
unique_dest() { # $1=каталог $2=имя файла → свободный путь (не перезаписывать!)
  local dir="$1" base="$2" name ext i=2 dest
  case "$base" in
    *.*) name="${base%.*}"; ext=".${base##*.}" ;;
    *)   name="$base"; ext="" ;;
  esac
  dest="$dir/$base"
  while [ -e "$dest" ]; do dest="$dir/$name-$i$ext"; i=$((i+1)); done
  printf '%s' "$dest"
}

move_done() { # $1=файл $2=каталог-приёмник $3=имя массива для отчёта
  local src="$1" destdir="$2" arr="$3" dest
  dest="$(unique_dest "$destdir" "${src##*/}")"
  if mv "$src" "$dest"; then
    if [ "$arr" = inbox ]; then MOVED_INBOX+=("${dest##*/}")
    else MOVED_PROCESSED+=("${dest##*/}"); fi
    echo "оригинал обработан: ${src##*/} → $dest"
  else
    WARNINGS+=("не удалось перенести $src")
  fi
}

run_conv() { # $1=метка $2=скрипт [аргументы…]; итоги в LAST_RC/CONV_ITEMS/FAILURES
  local label="$1" script="$2"; shift 2
  local t0=$SECONDS out rc summary sec
  echo "--- $label: $script $*"
  LAST_RC=0
  if [ ! -f "$SRC/$script" ]; then
    echo "НЕТ ФАЙЛА: $SRC/$script (обновить рабочий экземпляр: deploy.sh)"
    LAST_RC=127
    CONV_ITEMS+=("$label=127:0:скрипт отсутствует в $SRC")
    FAILURES+=("$label: нет скрипта")
    return
  fi
  out="$("$PYBIN" "$SRC/$script" "$@" 2>&1)" && rc=0 || rc=$?
  printf '%s\n' "$out"
  sec=$(( SECONDS - t0 ))
  summary="$(printf '%s\n' "$out" | grep '^итог:' | tail -n 1)"
  [ -n "$summary" ] || summary="$(printf '%s\n' "$out" | tail -n 1)"
  CONV_ITEMS+=("$label=$rc:$sec:$summary")
  if [ "$rc" -ne 0 ]; then FAILURES+=("$label: код выхода $rc"); fi
  LAST_RC=$rc
  echo "[$label] код $rc, ${sec} с"
}

# --- 2. классификация кармана (только верхний уровень) -----------------------
CLASS_OUT="$LOGS/.classification.$$"
if [ -d "$POCKET" ]; then
  "$PYBIN" - "$POCKET" >"$CLASS_OUT" <<'PY'
import json, re, sys, zipfile
from pathlib import Path

CONV_NAME = re.compile(r"^conversations(-\d+)?\.json$", re.I)
QWEN_NAME = re.compile(r"^chat-export-.*\.json$", re.I)

def verdict_of(chats):
    if isinstance(chats, dict):
        chats = chats.get("conversations")
    if not isinstance(chats, list):
        return None
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        if isinstance(chat.get("chat_messages"), list) and chat.get("uuid"):
            return "claude"   # uuid + chat_messages — формат claude.ai
        if isinstance(chat.get("mapping"), dict):
            return "chatgpt"  # дерево mapping — формат ChatGPT
    return None

pocket = Path(sys.argv[1])
for path in sorted(pocket.iterdir()):
    if not path.is_file():
        continue
    name = path.name
    try:
        if QWEN_NAME.match(name):
            print(f"qwen\t{path}")
            continue
        if name.lower().endswith(".zip"):
            verdict = None
            with zipfile.ZipFile(path) as zf:
                for info in zf.namelist():
                    base = info.replace("\\", "/").rsplit("/", 1)[-1]
                    if CONV_NAME.match(base):
                        verdict = verdict_of(json.loads(zf.read(info).decode("utf-8")))
                        break
            print(f"{verdict or 'unknown'}\t{path}")
            continue
        if CONV_NAME.match(name):
            verdict = verdict_of(json.loads(path.read_bytes().decode("utf-8")))
            print(f"{verdict or 'unknown'}\t{path}")
            continue
    except Exception as exc:
        print(f"unknown\t{path}\t{type(exc).__name__}: {exc}")
PY
  classification_rc=$?
  while IFS= read -r line || [ -n "$line" ]; do
    [ -n "$line" ] || continue
    cls="${line%%$'\t'*}"
    rest="${line#*$'\t'}"
    fpath="${rest%%$'\t'*}"
    note="${rest#*$'\t'}"
    [ "$note" = "$rest" ] && note=""
    case "$cls" in
      qwen)   QWEN_FILES+=("$fpath") ;;
      claude) CLAUDE_FILES+=("$fpath") ;;
      chatgpt)
        # ChatGPT-экспорт нативный: место ему — в корне inbox/ (до конвертеров)
        dest="$(unique_dest "$INBOX" "${fpath##*/}")"
        if mv "$fpath" "$dest"; then
          MOVED_INBOX+=("${dest##*/}")
          echo "нативный экспорт ChatGPT → $dest (chatgpt_export читает корень inbox/)"
        else
          WARNINGS+=("не удалось перенести $fpath в inbox/")
        fi
        ;;
      *)
        if [ -n "$note" ]; then
          WARNINGS+=("не разобрал ${fpath##*/}: $note — оставлен в кармане")
        else
          WARNINGS+=("незнакомый файл ${fpath##*/} — оставлен в кармане")
        fi
        LEFT_POCKET+=("${fpath##*/}")
        ;;
    esac
  done < "$CLASS_OUT"
  rm -f "$CLASS_OUT"
  [ "$classification_rc" -eq 0 ] || WARNINGS+=("классификация кармана завершилась с кодом $classification_rc")
  echo "карман: qwen ${#QWEN_FILES[@]}, claude ${#CLAUDE_FILES[@]}, в inbox перенесено ${#MOVED_INBOX[@]}, оставлено ${#LEFT_POCKET[@]}"
else
  echo "нет кармана: $POCKET"
fi

# --- 3. конвертеры (дефолтные входы каждого; идемпотентность внутри) --------
run_conv "qwen2chatgpt"      "qwen2chatgpt.py"
qwen_rc=$LAST_RC
run_conv "claudeweb2claude"  "claudeweb2claude.py"
claude_rc=$LAST_RC
run_conv "claudememory2claude" "claudememory2claude.py"
run_conv "opencode2claude"   "opencode2claude.py"

# --- 4. отработанные оригиналы → processed/ (только после успеха) ------------
if [ "$qwen_rc" -eq 0 ]; then
  if [ ${#QWEN_FILES[@]} -gt 0 ]; then
    for f in "${QWEN_FILES[@]}"; do move_done "$f" "$PROCESSED" processed; done
  fi
else
  [ ${#QWEN_FILES[@]} -eq 0 ] || WARNINGS+=("qwen2chatgpt упал — оригиналы оставлены в кармане (${#QWEN_FILES[@]} шт.)")
fi
if [ "$claude_rc" -eq 0 ]; then
  if [ ${#CLAUDE_FILES[@]} -gt 0 ]; then
    for f in "${CLAUDE_FILES[@]}"; do move_done "$f" "$PROCESSED" processed; done
  fi
else
  [ ${#CLAUDE_FILES[@]} -eq 0 ] || WARNINGS+=("claudeweb2claude упал — оригиналы оставлены в кармане (${#CLAUDE_FILES[@]} шт.)")
fi

# --- 5. статус в state.json ---------------------------------------------------
FINISHED_ISO=$(date -u +%Y-%m-%dT%H:%M:%SZ)
DURATION=$SECONDS
STATUS="ok"
[ ${#FAILURES[@]} -gt 0 ] && STATUS="partial"

STATE_ARGS=(--started "$STARTED_ISO" --finished "$FINISHED_ISO"
            --duration "$DURATION" --trigger "$TRIGGER" --status "$STATUS"
            --python "$PYBIN" --src "$SRC")
if [ ${#CONV_ITEMS[@]} -gt 0 ]; then
  for item in "${CONV_ITEMS[@]}"; do STATE_ARGS+=(--conv "$item"); done
fi
if [ ${#MOVED_PROCESSED[@]} -gt 0 ]; then
  for n in "${MOVED_PROCESSED[@]}"; do STATE_ARGS+=(--moved-processed "$n"); done
fi
if [ ${#MOVED_INBOX[@]} -gt 0 ]; then
  for n in "${MOVED_INBOX[@]}"; do STATE_ARGS+=(--moved-inbox "$n"); done
fi
if [ ${#LEFT_POCKET[@]} -gt 0 ]; then
  for n in "${LEFT_POCKET[@]}"; do STATE_ARGS+=(--left "$n"); done
fi
if [ ${#WARNINGS[@]} -gt 0 ]; then
  for w in "${WARNINGS[@]}"; do STATE_ARGS+=(--warning "$w"); done
fi
if [ ${#FAILURES[@]} -gt 0 ]; then
  for e in "${FAILURES[@]}"; do STATE_ARGS+=(--error "$e"); done
fi

if ! "$PYBIN" - "$STATE" "${STATE_ARGS[@]}" <<'PY'
import argparse, json, os, sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("state")
ap.add_argument("--started", required=True)
ap.add_argument("--finished", required=True)
ap.add_argument("--duration", type=int, required=True)
ap.add_argument("--trigger", required=True)
ap.add_argument("--status", required=True)
ap.add_argument("--python", default="")
ap.add_argument("--src", default="")
ap.add_argument("--conv", action="append", default=[])
ap.add_argument("--moved-processed", action="append", default=[])
ap.add_argument("--moved-inbox", action="append", default=[])
ap.add_argument("--left", action="append", default=[])
ap.add_argument("--warning", action="append", default=[])
ap.add_argument("--error", action="append", default=[])
ap.add_argument("--keep", type=int, default=20)
args = ap.parse_args(sys.argv[1:])

converters = {}
for item in args.conv:
    label, rest = item.split("=", 1)
    rc_s, sec_s, summary = rest.split(":", 2)
    converters[label] = {"exit": int(rc_s), "seconds": int(sec_s), "summary": summary}

entry = {
    "started": args.started, "finished": args.finished,
    "duration_sec": args.duration, "trigger": args.trigger, "status": args.status,
    "converters": converters,
    "moved_to_processed": args.moved_processed,
    "moved_to_inbox": args.moved_inbox,
    "left_in_pocket": args.left,
    "warnings": args.warning, "errors": args.error,
}
env = {"python": args.python, "src": args.src}

state_path = Path(args.state)
try:
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
except ValueError:
    state = {}
state.setdefault("version", 1)
state["runs_total"] = int(state.get("runs_total") or 0) + 1
state["updated"] = args.finished
state["env"] = env
state["last_run"] = entry
history = state.get("history") or []
history.insert(0, {k: entry[k] for k in ("finished", "trigger", "status", "duration_sec")})
state["history"] = history[: args.keep]

tmp = state_path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True))
os.replace(tmp, state_path)
PY
then
  echo "ПРЕДУПРЕЖДЕНИЕ: state.json не записан"
fi

# --- ротация логов ------------------------------------------------------------
ls -t "$LOGS"/convert-*.log 2>/dev/null | tail -n +$((KEEP_LOGS + 1)) | while IFS= read -r old; do
  rm -f "$old"
done

echo "=== готово: статус $STATUS, ${DURATION} с; в processed ${#MOVED_PROCESSED[@]}, в inbox ${#MOVED_INBOX[@]}; лог: $LOGFILE"
[ "$STATUS" = "ok" ] && exit 0 || exit 1
