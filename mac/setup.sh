#!/bin/bash
# One-time setup for the macOS port of Shramko Goggles Link (DJI Goggles 3).
# Safe to run again. Needs Homebrew (https://brew.sh) and an internet connection.
set -e
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
say() { printf '\n== %s\n' "$*"; }

# Homebrew (not always on PATH in a new Terminal right after installing it)
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [ -x "$b" ] && eval "$("$b" shellenv)" && break
done
if ! command -v brew >/dev/null; then
  echo "PropView needs Homebrew (free, https://brew.sh) for a few tools. Installing it asks for your Mac"
  echo "password (you type it; nothing is shown) and also installs Apple's Command Line Tools."
  read -r -p "Install Homebrew now? [Y/n] " a
  case "$a" in [nN]*) echo "Cancelled. Run this again when you are ready."; exit 1;; esac
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || exit 1
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    [ -x "$b" ] && eval "$("$b" shellenv)" && break
  done
  command -v brew >/dev/null || { echo "Homebrew did not install. See https://brew.sh"; exit 1; }
fi
BREW_PREFIX="$(brew --prefix)"

say "System tools (libusb, ffmpeg, adb)"
brew list libusb >/dev/null 2>&1 || brew install libusb
brew list ffmpeg >/dev/null 2>&1 || command -v ffmpeg >/dev/null || brew install ffmpeg
command -v adb >/dev/null || brew install --cask android-platform-tools

say "Python"
# A Homebrew (framework) Python is needed for the app's dialogs; it also runs the streamer.
# Pick a version that has pyobjc wheels.
pick_py() { ls "$BREW_PREFIX"/bin/python3.1[0-4] 2>/dev/null | sort -V | tail -1; }
PY="$(pick_py)"
if [ -z "$PY" ]; then
  brew install python@3.13
  PY="$(pick_py)"
fi
[ -x "$PY" ] || { echo "No Homebrew Python found after install. Run: brew install python@3.13"; exit 1; }
echo "using $PY ($("$PY" --version))"

say ".venv (runs the streamer)"
if [ -x .venv/bin/python ] && .venv/bin/python -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "exists"
else
  rm -rf .venv
  "$PY" -m venv .venv
fi
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q pyusb

say ".venv-gui (runs PropView.app)"
[ -x .venv-gui/bin/python ] || "$PY" -m venv .venv-gui
.venv-gui/bin/python -m pip install -q --upgrade pip
.venv-gui/bin/python -m pip install -q pyobjc-framework-Cocoa pyobjc-framework-WebKit

say "Native screen capture helper (lower latency, 100 fps)"
if xcrun -f swiftc >/dev/null 2>&1; then
  bash macos-native/build.sh || echo "(the helper did not build; the app uses ffmpeg capture instead)"
else
  echo "Apple's command line tools are missing, so the low-latency helper is skipped."
  echo "Optional: run  xcode-select --install  and then this script again."
fi

say "Goggles Integra / Goggles 2 support (goggles-bridge by Ammaar Alam, GPL-3.0)"
GB="third_party/goggles-bridge"
if [ -d "$GB/.git" ] || git clone -q https://github.com/Ammaar-Alam/goggles-bridge.git "$GB"; then
  [ -x "$GB/.venv/bin/python" ] || "$PY" -m venv "$GB/.venv"
  "$GB/.venv/bin/python" -m pip install -q -r "$GB/requirements.txt" && echo "Integra support: ok" \
    || echo "(Integra support did not install; Goggles 3 still works)"
else
  echo "(could not download goggles-bridge; Goggles 3 still works)"
fi

say "PropView.app"
chmod 755 mac/PropView.app/Contents/MacOS/Goggles mac/*.sh macos-native/*.sh 2>/dev/null || true
# files from a downloaded zip are quarantined; that makes macOS block the app
xattr -dr com.apple.quarantine "$ROOT" 2>/dev/null || true
# ad-hoc signature: lets macOS remember the Screen Recording permission for the app
codesign --force --deep -s - mac/PropView.app >/dev/null 2>&1 || echo "(could not sign the app; it still works)"
# where the project lives, so a copy of the app in /Applications or the Dock still finds it
mkdir -p "$HOME/Library/Application Support/Goggles"
printf '%s' "$ROOT" > "$HOME/Library/Application Support/Goggles/repo-path"

say "Checks"
FAIL=0
if .venv/bin/python -c "
import sys; sys.path.insert(0, 'mac'); import _macenv
ok, what = _macenv.libusb_ok(); print('libusb:', what); sys.exit(0 if ok else 1)"; then :; else FAIL=1; fi
if [ -x macos-native/sgl-capture ]; then echo "capture: native helper (ScreenCaptureKit)"; else echo "capture: ffmpeg avfoundation (helper not built)"; fi
if .venv-gui/bin/python -c 'import AppKit, objc' 2>/dev/null; then echo "dialogs: ok"; else echo "dialogs: pyobjc failed"; FAIL=1; fi
if command -v adb >/dev/null; then echo "adb: $(adb version | head -1)"; else echo "adb: missing"; FAIL=1; fi
if command -v ffmpeg >/dev/null; then
  echo "ffmpeg: $(ffmpeg -version | head -1)"
  ffmpeg -hide_banner -encoders 2>/dev/null | grep -q h264_videotoolbox && echo "Apple hardware encoder: ok" \
    || echo "Apple hardware encoder: not in this ffmpeg (x264 will be used)"
else
  echo "ffmpeg: missing"; FAIL=1
fi

echo
if [ "$FAIL" = 0 ]; then
  echo "Setup done. Open PropView again (or double-click Start PropView.command in a project folder)."
  echo "Next: run the no-goggles self-test:   bash \"$ROOT/mac/selftest_mac.sh\""
  echo "Then open mac/PropView.app (you can drag a copy to Applications or the Dock)."
else
  echo "Setup finished with problems (see above). Fix them and run this script again."
  exit 1
fi
