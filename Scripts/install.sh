#!/bin/bash
# Build Decelerate (Release) and install it like a regular Mac app: close the
# running copy, build, replace /Applications/Decelerate.app, and launch it.
#
#   ./Scripts/install.sh              # build Release and install to /Applications
#   ./Scripts/install.sh --user       # build and install to ~/Applications
#   ./Scripts/install.sh --help
#
# The app is replaced only after the new build exists, so a compile error leaves
# the installed copy (and the pointer curves it owns) untouched.
#
# Exit status is non-zero only for something the user has to fix: a failed build,
# a failed copy, or an app that ends up running that is not the one just
# installed.
set -euo pipefail
cd "$(dirname "$0")/.."

DEST_DIR="/Applications"
for arg in "$@"; do
  case "$arg" in
    --system) DEST_DIR="/Applications" ;; # kept for backwards compat
    --user)   DEST_DIR="$HOME/Applications" ;;
    --help|-h)
      sed -n '2,/^set /p' "$0" | sed -e 's/^# \{0,1\}//' -e '/^set -euo/d'
      exit 0
      ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 1 ;;
  esac
done

SRC="dist/Decelerate.app"
DEST="$DEST_DIR/Decelerate.app"
BIN="$DEST/Contents/MacOS/Decelerate"
BUNDLE_ID="com.decelerate.app"

# LaunchServices keys on the bundle identifier, so a second copy in the other
# Applications folder is not a harmless leftover: `open`, Spotlight and the login
# item can all land on it, and the "installed" message below would then describe
# a build that is not the one just built. Install replaces both slots.
if [[ "$DEST_DIR" == "$HOME/Applications" ]]; then
  STALE="/Applications/Decelerate.app"
else
  STALE="$HOME/Applications/Decelerate.app"
fi

# 1. Close the running copy ---------------------------------------------------
#
# Quit gracefully first: Decelerate puts the system's pointer curves back in
# applicationWillTerminate, and a signal skips that. If the app refuses to quit
# (no Automation permission, a stuck restore), a forced close is still safe: the
# crash-safe snapshot it persists repairs the pointer on the next launch, which
# is exactly what happens here a few lines later.
if pgrep -x Decelerate >/dev/null 2>&1; then
  echo "Quitting the running copy…"
  osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
  for _ in $(seq 1 25); do
    pgrep -x Decelerate >/dev/null 2>&1 || break
    sleep 0.2
  done
  if pgrep -x Decelerate >/dev/null 2>&1; then
    echo "warning: Decelerate did not quit cleanly; forcing it closed" >&2
    pkill -x Decelerate >/dev/null 2>&1 || true
    sleep 0.5
  fi
  if pgrep -x Decelerate >/dev/null 2>&1; then
    echo "error: Decelerate is still running (pid $(pgrep -x Decelerate | tr '\n' ' '))." >&2
    exit 1
  fi
fi

# 2. Build --------------------------------------------------------------------
echo "Building Decelerate (Release)…"
./Scripts/build.sh Release
[[ -d "$SRC" ]] || { echo "error: build did not produce $SRC" >&2; exit 1; }

echo "Verifying signature…"
codesign --verify --deep --strict --verbose=2 "$SRC" 2>&1 | tail -n 5

# 3. Replace the installed copy ----------------------------------------------
mkdir -p "$DEST_DIR"

# Some Macs make /Applications admin-only. Take sudo for the writes only, so the
# verification below still runs as the user; the next run re-detects this.
SUDO=""
if [[ ! -w "$DEST_DIR" ]]; then
  echo "(Need admin to write to $DEST_DIR — will use sudo)"
  SUDO="sudo"
fi

for dir in "$DEST" "$STALE"; do
  [[ -e "$dir" ]] || continue
  echo "Removing ${dir}…"
  $SUDO rm -rf "$dir"
done

echo "Installing to ${DEST}…"
# rsync rather than cp -R: it keeps the bundle's signature and metadata, and
# --delete drops Frameworks left behind by an older build.
if command -v rsync >/dev/null 2>&1; then
  $SUDO rsync -a --delete "$SRC/" "$DEST/"
else
  $SUDO cp -R "$SRC" "$DEST_DIR/"
fi

[[ -x "$BIN" ]] || { echo "error: $BIN is missing after the copy" >&2; exit 1; }
xattr -cr "$DEST" 2>/dev/null || true

echo "Verifying installed copy…"
codesign --verify --deep --strict --verbose=2 "$DEST" 2>&1 | tail -n 5

# 4. Launch -------------------------------------------------------------------
echo "Launching…"
if ! open "$DEST"; then
  echo "error: installed to $DEST but macOS could not launch it; open it from there." >&2
  exit 1
fi

# LaunchServices can report the just-replaced bundle as gone (error -600) for a
# moment after the old instance quits, so retry briefly.
for _ in $(seq 1 25); do
  pgrep -x Decelerate >/dev/null 2>&1 && break
  sleep 0.2
  open "$DEST" >/dev/null 2>&1 || true
done

RUNNING_PIDS="$(pgrep -x Decelerate || true)"
if [[ -z "$RUNNING_PIDS" ]]; then
  echo "error: installed to $DEST but it did not start; launch it from there." >&2
  exit 1
fi

# Only claim success for the build that was just installed: a stale instance
# running from somewhere else would otherwise satisfy every check above.
NEW_FOUND=0
for pid in $RUNNING_PIDS; do
  if [[ "$(ps -p "$pid" -o comm= 2>/dev/null)" == "$BIN" ]]; then
    NEW_FOUND=1
    break
  fi
done
if [[ "$NEW_FOUND" -ne 1 ]]; then
  echo "error: a Decelerate process is running, but not $BIN (pid $RUNNING_PIDS)." >&2
  echo "       Quit it and launch $DEST manually." >&2
  exit 1
fi

echo "Installed. Decelerate is running from $DEST; 'Launch at login' is in its settings."
