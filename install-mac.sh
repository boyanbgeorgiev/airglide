#!/usr/bin/env bash
# Installs Airglide on a Mac: ~/Applications/Airglide.app with its own Python inside, so macOS
# asks for Accessibility, Screen Recording and the microphone for "Airglide".
#
#   curl -fsSL https://raw.githubusercontent.com/<owner>/<repo>/main/install-mac.sh | bash
# or, from a checkout:  ./install-mac.sh
set -euo pipefail
REPO="${AIRGLIDE_REPO:-boyanbgeorgiev/airglide}"
APP="$HOME/Applications/Airglide.app"
PYVER=3.12
say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

[[ "$(uname)" == "Darwin" ]] || { echo "Това е инсталаторът за Mac. За Linux: ./install.sh"; exit 1; }

# The source: this checkout, or the latest from GitHub.
SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [[ ! -d "$SRC/airglide" ]]; then
  say "Свалям Airglide от GitHub ($REPO)"
  TMP="$(mktemp -d)"
  if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
    gh api "repos/$REPO/tarball/main" > "$TMP/src.tgz"
  else
    curl -fsSL "https://github.com/$REPO/archive/refs/heads/main.tar.gz" -o "$TMP/src.tgz"
  fi
  tar -xzf "$TMP/src.tgz" -C "$TMP"
  SRC="$(find "$TMP" -maxdepth 1 -mindepth 1 -type d | head -1)"
fi

# Python: a standalone build from uv (no Homebrew or Xcode needed).
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  say "Инсталирам uv (за Python)"
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
fi
say "Python $PYVER"
uv python install "$PYVER" >/dev/null
PY="$(uv python find "$PYVER")"
PY="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$PY" 2>/dev/null || readlink -f "$PY")"
HOME_PY="$(dirname "$(dirname "$PY")")"

say "Правя $APP"
osascript -e 'quit app "Airglide"' >/dev/null 2>&1 || true
pkill -x Airglide >/dev/null 2>&1 || true
sleep 1
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
# The interpreter is the app's own executable; its library and stdlib sit next to it, where
# Python and the loader look (@executable_path/../lib).
cp -f "$PY" "$APP/Contents/MacOS/Airglide"
rsync -a --delete --exclude 'site-packages' "$HOME_PY/lib/" "$APP/Contents/lib/"
SITE="$APP/Contents/lib/python$PYVER/site-packages"
mkdir -p "$SITE"
rm -f "$APP/Contents/lib/python$PYVER/EXTERNALLY-MANAGED"
EXE="$APP/Contents/MacOS/Airglide"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>org.airglide.app</string>
  <key>CFBundleName</key><string>Airglide</string>
  <key>CFBundleDisplayName</key><string>Airglide</string>
  <key>CFBundleExecutable</key><string>Airglide</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.2.0</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Airglide слуша, когато го пуснеш с ⌥Space, и разпознава какво казваш.</string>
  <key>NSAppleEventsUsageDescription</key><string>Airglide работи в приложенията ти, когато го помолиш.</string>
  <key>LSEnvironment</key><dict><key>AIRGLIDE_BUNDLE</key><string>1</string></dict>
</dict></plist>
PLIST

say "Пакети (PySide6, pyobjc, Whisper… първия път ~300 MB)"
# uv installs straight into the app's own interpreter (it needs no pip of its own).
uv pip install --quiet --python "$EXE" --break-system-packages --upgrade PySide6-Essentials pyobjc-core pyobjc-framework-Cocoa \
  pyobjc-framework-Quartz pyobjc-framework-ApplicationServices pyobjc-framework-AVFoundation \
  sounddevice numpy pillow anthropic httpx faster-whisper keyring sherpa-onnx

say "Копирам Airglide"
rm -rf "$APP/Contents/Resources/app"
mkdir -p "$APP/Contents/Resources/app"
cp -R "$SRC/airglide" "$APP/Contents/Resources/app/"
find "$APP/Contents/Resources/app" -name '__pycache__' -prune -exec rm -rf {} +
# Started by macOS (Finder, login) the interpreter gets no arguments: a .pth hook runs the app
# then. AIRGLIDE_BUNDLE comes from LSEnvironment and is removed at once, so the processes the
# app starts (the Claude Code tool server, the microphone) run normally.
cat > "$SITE/airglide_boot.py" <<'PYBOOT'
import os
import sys

_app = os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(sys.executable)), "..", "Resources", "app"))
if os.path.isdir(_app) and _app not in sys.path:
    sys.path.insert(0, _app)
os.environ.setdefault("PYTHONPATH", _app)
if os.environ.pop("AIRGLIDE_BUNDLE", None) == "1":
    os.environ["PATH"] = os.pathsep.join([os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin",
                                          "/usr/local/bin", os.environ.get("PATH", "/usr/bin:/bin")])
    # Started by macOS there is no terminal: what it prints goes to ~/Library/Logs/Airglide.log.
    _log = os.path.expanduser("~/Library/Logs/Airglide.log")
    try:
        os.makedirs(os.path.dirname(_log), exist_ok=True)
        if os.path.exists(_log) and os.path.getsize(_log) > 2_000_000:
            os.replace(_log, _log + ".old")
        sys.stdout = sys.stderr = open(_log, "a", buffering=1, encoding="utf-8")
        import faulthandler
        import signal
        faulthandler.enable(sys.stderr)
        faulthandler.register(signal.SIGUSR1, file=sys.stderr, all_threads=True)   # kill -USR1: where it is
    except OSError:
        pass
    from airglide.app import main
    sys.exit(main(["airglide", "open"]))
PYBOOT
echo "import airglide_boot" > "$SITE/airglide_boot.pth"

say "Подписвам приложението (ad hoc)"
codesign --force --sign - --identifier org.airglide.app "$APP" >/dev/null 2>&1 \
  || codesign --force --sign - --identifier org.airglide.app "$EXE" >/dev/null 2>&1 || true

mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/airglide" <<SH
#!/bin/sh
exec "$EXE" -m airglide "\$@"
SH
chmod +x "$HOME/.local/bin/airglide"

say "Skill за агентите (Claude Code, Codex): могат да пускат Airglide за задачи на десктопа"
for d in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
  mkdir -p "$d/airglide" && cp -f "$SRC/skills/airglide/SKILL.md" "$d/airglide/SKILL.md"
done

say "Пускане при влизане"
mkdir -p "$HOME/Library/LaunchAgents"
AGENT="$HOME/Library/LaunchAgents/org.airglide.app.plist"
cat > "$AGENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.airglide.app</string>
  <key>ProgramArguments</key><array><string>/usr/bin/open</string><string>-g</string><string>-a</string><string>$APP</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
PLIST

if [[ -z "${AIRGLIDE_NO_MODELS:-}" ]]; then
  say "Модел за локално разпознаване (~480 MB, само първия път; резерва, ако Groq не отговори)"
  "$EXE" -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')" \
    >/dev/null 2>&1 || echo "  (ще се свали при първото говорене)"
  "$EXE" -c "from airglide import voice; voice.download_model()" >/dev/null 2>&1 || true
fi

if ! command -v claude >/dev/null && [[ ! -x "$HOME/.local/bin/claude" ]]; then
  echo
  echo "Airglide ползва Claude абонамента ти през Claude Code. Инсталирай го и влез веднъж:"
  echo "  curl -fsSL https://claude.ai/install.sh | bash && claude"
fi

if [[ -z "${AIRGLIDE_NO_START:-}" ]]; then
  say "Пускам Airglide"
  open -a "$APP"
fi
cat <<TXT

Готово. Airglide е в лентата с менюта горе (иконата).
  ⌥Space  — говори (спира сам, когато замълчиш)
  ⌥⌘G     — покажи / скрий лентата за писане
Първия път се отваря прозорец, който минава през всичко: разрешенията на macOS (Accessibility,
Screen Recording, Microphone), влизането в Claude, ключа за Groq и първата команда. После:
  иконата → Настройки… → Разпознаване → Groq (безплатен ключ от console.groq.com, за български глас)
  иконата → Настрой гласа ми… — прочети няколко изречения
  иконата → Провери настройката… — какво още липсва
TXT
