#!/bin/bash
# deploy.sh — выложить рабочий комплект в ~/brain/tools/ (PLAN.md §3).
#
# Исходники живут в этом репозитории, рабочий экземпляр — в ~/brain/tools/
# (оттуда его берёт LaunchAgent com.anastasia.brain-converters). После правки
# конвертеров запускать этот скрипт, иначе фон продолжит работать по старой
# копии. Состояние (state-*.json, логи, флаг) не трогается — копируются
# только скрипты.
#
# Разовое подключение фона (уже сделано на шаге 5):
#   launchctl load ~/Library/LaunchAgents/com.anastasia.brain-converters.plist
# Отключить фон: rm ~/brain/tools/converter.enabled (plist остаётся, скрипт
# выходит молча); вернуть: touch ~/brain/tools/converter.enabled.
set -e

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DST="$HOME/brain/tools"

FILES=(
  convert_imports.sh
  qwen2chatgpt.py
  opencode2claude.py
  claudeweb2claude.py
  claudememory2claude.py
  brain_purge.py
  chats_picker.py
  scan_claude_export.py
)

mkdir -p "$DST/logs"
for f in "${FILES[@]}"; do
  if ! [ -f "$SRC/$f" ]; then
    echo "нет исходника: $SRC/$f" >&2
    exit 1
  fi
  cp "$SRC/$f" "$DST/$f"
done
chmod +x "$DST/convert_imports.sh" "$DST/chats_picker.py" "$DST/scan_claude_export.py"

echo "скопировано в $DST:"
printf '  %s\n' "${FILES[@]}"
