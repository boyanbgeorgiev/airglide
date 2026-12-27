#!/usr/bin/env bash
# Installs Airglide for the current user (no root needed if the system packages are there).
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/airglide"
VENV="$DATA/venv"
BIN="$HOME/.local/bin"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

missing=()
python3 -c 'import PySide6' 2>/dev/null || missing+=(python3-pyside6)
python3 -c 'import dbus' 2>/dev/null || missing+=(python3-dbus)
python3 -c 'import gi' 2>/dev/null || missing+=(python3-gobject)
python3 -c 'import PIL' 2>/dev/null || missing+=(python3-pillow)
command -v spectacle >/dev/null || missing+=(spectacle)
command -v wl-copy >/dev/null || missing+=(wl-clipboard)
command -v pw-record >/dev/null || missing+=(pipewire-utils)
command -v espeak-ng >/dev/null || missing+=(espeak-ng)
command -v gtk-launch >/dev/null || missing+=(gtk3)
if ((${#missing[@]})); then
  echo "Липсват системни пакети. Инсталирай ги и пусни скрипта пак:"
  echo "  sudo dnf install ${missing[*]}"
  exit 1
fi

if [[ ! -w /dev/uinput ]]; then
  echo "Airglide управлява клавиатурата и мишката през /dev/uinput, а нямаш достъп до него."
  echo "Пусни веднъж:"
  echo "  echo 'KERNEL==\"uinput\", TAG+=\"uaccess\"' | sudo tee /etc/udev/rules.d/60-airglide-uinput.rules"
  echo "  sudo udevadm control --reload && sudo udevadm trigger /dev/uinput"
  exit 1
fi

say "Python среда в $VENV"
[[ -x "$VENV/bin/python" ]] || python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/pip" install -q --upgrade anthropic faster-whisper keyring sherpa-onnx

say "Копирам приложението"
rm -rf "$DATA/app"
mkdir -p "$DATA/app"
cp -r "$SRC/airglide" "$DATA/app/"
find "$DATA/app" -name '__pycache__' -prune -exec rm -rf {} +

# Airglide's own copy of the interpreter: KWin lets programs take screenshots directly (~0.05 s
# instead of ~1.5 s through spectacle) only when a .desktop file names their executable, and
# naming the system python would allow it to every Python program.
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS"
PY="$VENV/bin/airglide-python"
cp -f "$(readlink -f "$VENV/bin/python")" "$PY.new" && mv -f "$PY.new" "$PY"
"$PY" -c 'import sys' 2>/dev/null || PY="$VENV/bin/python"
cat > "$APPS/org.airglide.capture.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Airglide screen capture
Comment=Lets Airglide take screenshots through KWin
Exec=$VENV/bin/airglide-python
NoDisplay=true
X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2
DESK
command -v kbuildsycoca6 >/dev/null && kbuildsycoca6 >/dev/null 2>&1 || true

# Apps describe their buttons by name (for "click on Send") while accessibility is on; this
# setting keeps it on after a restart (browsers and Electron apps read it when they start).
gsettings set org.gnome.desktop.interface toolkit-accessibility true 2>/dev/null || true
busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true 2>/dev/null || true

mkdir -p "$BIN"
cat > "$BIN/airglide" <<SH
#!/bin/sh
PYTHONPATH="$DATA/app" exec "$PY" -m airglide "\$@"
SH
chmod +x "$BIN/airglide"

ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
mkdir -p "$ICONS"
cp "$SRC/data/airglide.svg" "$ICONS/airglide.svg"

cat > "$APPS/airglide.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Airglide
GenericName=Desktop assistant
GenericName[bg]=Асистент за работния плот
Comment=Talk or type; it answers and works in your apps
Comment[bg]=Говори или пиши — отговаря и работи в приложенията ти
Exec=$BIN/airglide show
Icon=airglide
Terminal=false
Categories=Utility;
Keywords=assistant;voice;ai;асистент;
StartupNotify=false
DESK

AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
mkdir -p "$AUTOSTART"
sed 's#show$#background#' "$APPS/airglide.desktop" > "$AUTOSTART/airglide.desktop"
echo "X-KDE-autostart-phase=2" >> "$AUTOSTART/airglide.desktop"
update-desktop-database "$APPS" 2>/dev/null || true

say "Skill за агентите (Claude Code, Codex): могат да пускат Airglide за задачи на десктопа"
for d in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
  mkdir -p "$d/airglide" && cp -f "$SRC/skills/airglide/SKILL.md" "$d/airglide/SKILL.md"
done

say "Модел за разпознаване на говор (свалят се ~480 MB само първия път)"
"$VENV/bin/python" -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')" \
  || echo "  (ще се свали при първото говорене)"

say "Модел за гласов отпечатък (~26 MB, за „Настрой гласа ми“)"
PYTHONPATH="$DATA/app" "$VENV/bin/python" -c "from airglide import voice; voice.download_model()" \
  || echo "  (ще се свали при настройката на гласа)"

say "Готово. Пускам Airglide…"
"$BIN/airglide" quit >/dev/null 2>&1 || true
# The old one needs a moment to close (it stops Claude Code); the new one exits if the old
# still holds the bus name, so wait for the name to be free.
for _ in $(seq 1 30); do
  gdbus call --session -d org.freedesktop.DBus -o /org/freedesktop/DBus \
    -m org.freedesktop.DBus.NameHasOwner org.airglide.Linux 2>/dev/null | grep -q true || break
  sleep 0.5
done
# Start it as its own user unit: a child of this shell would be stopped together with the
# terminal or agent session that ran the installer.
if command -v systemd-run >/dev/null && systemctl --user is-system-running >/dev/null 2>&1 \
    || systemctl --user show-environment >/dev/null 2>&1; then
  systemd-run --user --collect --quiet --unit="app-airglide-$(date +%s)" "$BIN/airglide" show
else
  setsid nohup "$BIN/airglide" show >/dev/null 2>&1 < /dev/null &
fi
echo
echo "  Meta+Alt+G  — лентата (пиши)"
echo "  Meta+Space  — микрофон: пуска и спира диктовката"
echo "  Първия път се отваря прозорец, който минава през останалото: Claude, Groq и първа команда."
echo "  После всичко е в иконата в трея → Настройки… (API ключ: Мислене, Groq: Разпознаване)"
