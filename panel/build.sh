#!/bin/sh
# Сборка значка ImportBar и установка в ~/Applications/ImportBar.app
# (по выкройке menubar/build.sh проекта мозга; PLAN.md §3.6, шаг 8).
# Запущенный экземпляр перезапускается.
#
# Флаги:
#   --build-only    собрать без установки;
#   --enable-login  после установки включить автозапуск (SMAppService,
#                   Системные настройки → Основные → Объекты входа).
set -e
cd "$(dirname "$0")"
BUILD=build/ImportBar.app
APP="$HOME/Applications/ImportBar.app"

rm -rf "$BUILD"
mkdir -p "$BUILD/Contents/MacOS"
cp Info.plist "$BUILD/Contents/Info.plist"
# Рабочий экземпляр конвертеров — в Info.plist (ToolsDir); сборка без неё — ~/brain/tools.
/usr/libexec/PlistBuddy -c "Add :ToolsDir string $HOME/brain/tools" "$BUILD/Contents/Info.plist"
xcrun swiftc -O -swift-version 5 -parse-as-library -module-cache-path "$PWD/build/module-cache" \
    -o "$BUILD/Contents/MacOS/ImportBar" ImportBar.swift
codesign --force --sign - "$BUILD"
if [ "${1:-}" = "--build-only" ]; then
    echo "собрано: $PWD/$BUILD"
    exit 0
fi

running=0
pgrep -x ImportBar >/dev/null && running=1 && pkill -x ImportBar
mkdir -p "$HOME/Applications"
rm -rf "$APP"
cp -R "$BUILD" "$APP"
echo "установлено: $APP"
if [ "${1:-}" = "--enable-login" ]; then
    "$APP/Contents/MacOS/ImportBar" --enable-login
fi
[ "$running" = 1 ] && open "$APP" && echo "перезапущен"
exit 0
