#!/bin/bash
# One click: double-click this file in Finder. It sets everything up (first time only), checks the Mac
# can make a goggle-ready stream, waits for your DJI Goggles 3 and opens PropView.
# Part of Shramko Goggles Link (AGPL-3.0-or-later).
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
STAMP="$HOME/Library/Application Support/Goggles/setup-done"
step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
pause_exit() { echo; read -r -p "Press Return to close this window." _; exit "${1:-0}"; }

echo "PropView 1.1 for Mac by Jonathan Bridges (DJI Goggles 3, Goggles Integra / 2)"

# 1. Homebrew
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)" && break; done
if ! command -v brew >/dev/null; then
  step "Homebrew is needed (one time)"
  echo "It installs the tools this app uses. It will ask for your Mac password (you type it, nothing is shown)."
  read -r -p "Install Homebrew now? [Y/n] " a
  case "$a" in [nN]*) echo "Cancelled."; pause_exit 1;; esac
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || { echo "Homebrew install failed."; pause_exit 1; }
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)" && break; done
fi

# 2. Setup (first run, or if anything is missing)
if [ ! -f "$STAMP" ] || [ ! -x .venv/bin/python ] || [ ! -x .venv-gui/bin/python ]; then
  step "Setting up (first time takes a few minutes)"
  if ! bash mac/setup.sh; then echo; echo "Setup failed - see the lines above."; pause_exit 1; fi

  # 3. Self-test, no goggles needed
  step "Self-test: can this Mac make a stream the goggles accept?"
  echo "If macOS asks for Screen Recording permission, allow it for Terminal, then run this file again."
  if ! bash mac/selftest_mac.sh; then
    echo; echo "The self-test reported a problem (see above). Send these lines for help."
    read -r -p "Continue anyway? [y/N] " a
    case "$a" in [yY]*) ;; *) pause_exit 1;; esac
  fi
  mkdir -p "$(dirname "$STAMP")" && date > "$STAMP"
else
  echo "Already set up. (To redo setup, delete: $STAMP)"
fi

# 3b. Low-latency capture helper: build it if it is missing or its source changed
if [ ! -x macos-native/sgl-capture ] || [ macos-native/sgl-capture.swift -nt macos-native/sgl-capture ]; then
  step "Low-latency screen capture helper"
  if ! xcrun -f swiftc >/dev/null 2>&1; then
    echo "It needs Apple's Command Line Tools (free, from Apple). A window will ask to install them:"
    echo "click Install, wait until it finishes, then come back here."
    xcode-select --install 2>/dev/null
    read -r -p "Press Return when the Command Line Tools install has finished... " _
  fi
  if xcrun -f swiftc >/dev/null 2>&1; then
    echo "Building (once, about a minute)..."
    if bash macos-native/build.sh; then echo "Low-latency capture: ON"
    else echo "!! It did not build (see above). The app will use the slower ffmpeg capture."; read -r -p "Press Return to continue " _; fi
  else
    echo "!! No Swift compiler yet, so the app uses the slower ffmpeg capture. Run this file again after installing."
    read -r -p "Press Return to continue " _
  fi
fi
[ -x macos-native/sgl-capture ] && echo "Capture: low-latency helper" || echo "Capture: ffmpeg (slower)"

# 4. Wait for the goggles
step "Connect the goggles"
found() { ioreg -p IOUSB -l -w0 2>/dev/null | grep -q '"idVendor" = 11427'; }
if ! found; then
  echo "Plug the DJI Goggles 3 into this Mac with a USB-C DATA cable, THEN power them on."
  echo "Waiting... (Ctrl+C to stop)"
  until found; do sleep 2; done
fi
echo "Goggles found on USB."

# the PropView window needs WebKit for Python (added in 1.1; older setups lack it)
if [ -x .venv-gui/bin/python ] && ! .venv-gui/bin/python -c 'import WebKit' 2>/dev/null; then
  step "Adding the PropView window (once)"
  .venv-gui/bin/python -m pip install -q pyobjc-framework-WebKit || echo "(not installed; PropView uses its dialogs)"
fi

# 5. Open the app (signed again first: macOS refuses an app whose files changed since it was signed)
step "Opening PropView"
chmod 755 mac/PropView.app/Contents/MacOS/Goggles
xattr -dr com.apple.quarantine mac/PropView.app 2>/dev/null
codesign --force --deep -s - mac/PropView.app >/dev/null 2>&1 || echo "(could not sign the app)"
open "$ROOT/mac/PropView.app"
echo "Choose 'Test pattern' first, then 'My screen'. Use Stop in the app when you are done."
echo "Logs: ~/Library/Logs/Goggles/stream.log"
sleep 3
