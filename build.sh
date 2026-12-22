#!/bin/sh
# Lazy Janitor.app 번들을 만들고 dist/LazyJanitor.zip으로 묶는다.
set -eu
cd "$(dirname "$0")"
APP="dist/Lazy Janitor.app"
rm -rf dist
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp app-template/Info.plist "$APP/Contents/Info.plist"
cp app-template/launcher "$APP/Contents/MacOS/launcher"
cp lazy_janitor.py "$APP/Contents/Resources/lazy_janitor.py"
chmod +x "$APP/Contents/MacOS/launcher"
(cd dist && zip -r LazyJanitor.zip "Lazy Janitor.app" >/dev/null)
echo "built: dist/LazyJanitor.zip"
