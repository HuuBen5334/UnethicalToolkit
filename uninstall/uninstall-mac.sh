#!/bin/bash
# Uninstall Workbench from this Mac.
#
#   bash uninstall-mac.sh              show what will be removed, ask, then remove it
#   bash uninstall-mac.sh --keep-data  keep each tool's own data (Doc Chat documents,
#                                      PDF editor files, download history, the
#                                      background-removal model)
#   bash uninstall-mac.sh --dry-run    only show what would be removed
#   bash uninstall-mac.sh --yes        don't ask (for scripts)
#
# Files you made with Workbench and saved in your own folders (downloads, converted
# videos, edited PDFs, processed images) are never touched.
#
# WORKBENCH_APP_DIRS (space-separated) replaces the folders searched for the app;
# the tests use it with a throwaway HOME.

set -euo pipefail

BUNDLE_ID="io.github.huuben5334.workbench"
KEEP_DATA=0 DRY_RUN=0 YES=0

for arg in "$@"; do
  case "$arg" in
    --keep-data) KEEP_DATA=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --yes|-y) YES=1 ;;
    -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" = 0 ]; then
  echo "Run this as yourself, not with sudo: Workbench is installed for your user only." >&2
  exit 1
fi
[ -n "${HOME:-}" ] && [ -d "$HOME" ] || { echo "HOME isn't set." >&2; exit 1; }

LIB="$HOME/Library"
DATA="$LIB/Application Support/Workbench"
read -r -a APP_DIRS <<< "${WORKBENCH_APP_DIRS:-/Applications $HOME/Applications}"

bundle_id() { /usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$1/Contents/Info.plist" 2>/dev/null || true; }

# ---- What's there ----
apps=() targets=()
for dir in "${APP_DIRS[@]}"; do
  [ -d "$dir" ] || continue
  for app in "$dir"/*.app; do
    [ -d "$app" ] && [ "$(bundle_id "$app")" = "$BUNDLE_ID" ] && apps+=("$app")
  done
  # A half-finished in-app update leaves a staging folder next to the app.
  for stage in "$dir"/.Workbench-update-*; do
    [ -e "$stage" ] && targets+=("$stage")
  done
done
targets=("${apps[@]+"${apps[@]}"}" "${targets[@]+"${targets[@]}"}")

if [ "$KEEP_DATA" = 1 ]; then
  # Everything in the data folder except data/ (each tool's own files).
  if [ -d "$DATA" ]; then
    for item in "$DATA"/* "$DATA"/.[!.]*; do
      [ -e "$item" ] && [ "$(basename "$item")" != data ] && targets+=("$item")
    done
  fi
else
  [ -e "$DATA" ] && targets+=("$DATA")
fi

for p in \
  "$LIB/Logs/Workbench" \
  "$LIB/Preferences/$BUNDLE_ID.plist" \
  "$LIB/Caches/$BUNDLE_ID" \
  "$LIB/WebKit/$BUNDLE_ID" \
  "$LIB/HTTPStorages/$BUNDLE_ID" \
  "$LIB/HTTPStorages/$BUNDLE_ID.binarycookies" \
  "$LIB/Saved Application State/$BUNDLE_ID.savedState"; do
  [ -e "$p" ] && targets+=("$p")
done
# Downloaded updates the app didn't get to delete.
tmp="${TMPDIR:-/tmp}"
for p in "${tmp%/}"/Workbench-update-*.zip; do
  [ -e "$p" ] && targets+=("$p")
done

if [ "${#targets[@]}" = 0 ]; then
  echo "Workbench isn't installed for this user: nothing to remove."
  exit 0
fi

echo "This will remove:"
for p in "${targets[@]}"; do
  size="$(du -sh "$p" 2>/dev/null | cut -f1)"
  printf '  %6s  %s\n' "${size:-?}" "${p/#$HOME/~}"
done
if [ "$KEEP_DATA" = 1 ] && [ -d "$DATA/data" ]; then
  echo "Keeping your tools' data: ${DATA/#$HOME/~}/data"
fi
echo "Files you saved in your own folders are not touched."

if [ "$DRY_RUN" = 1 ]; then
  echo "(Dry run: nothing was removed.)"
  exit 0
fi

if [ "$YES" != 1 ]; then
  if [ ! -t 0 ]; then
    echo "Not asking without a terminal: run it again with --yes to confirm." >&2
    exit 1
  fi
  read -r -p "Remove these? This can't be undone. [y/N] " answer
  case "$answer" in y|Y|yes|YES) ;; *) echo "Nothing was removed."; exit 0 ;; esac
fi

# ---- Quit Workbench and its tools ----
running() { pgrep -f "$1" >/dev/null 2>&1; }
for app in "${apps[@]+"${apps[@]}"}"; do
  exe="$app/Contents/MacOS/"
  if running "$exe"; then
    echo "Quitting Workbench…"
    osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
    for _ in $(seq 1 20); do running "$exe" || break; sleep 0.5; done
    if running "$exe"; then
      echo "Workbench is still open (it may be waiting on a question). Quit it, then run this again." >&2
      exit 1
    fi
  fi
done
# Tool servers run from Workbench's own Python environments; they stop with the
# app, but one left behind would hold files open.
if pgrep -f "$DATA/envs/" >/dev/null 2>&1; then
  pkill -f "$DATA/envs/" || true
  sleep 1
fi

# ---- Remove ----
lsregister=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
for app in "${apps[@]+"${apps[@]}"}"; do
  # Take it out of "Open With" before the app is gone.
  [ -x "$lsregister" ] && "$lsregister" -u "$app" >/dev/null 2>&1 || true
done
if [ -e "$LIB/Preferences/$BUNDLE_ID.plist" ]; then
  # Through cfprefsd, so a cached copy doesn't write the settings back.
  defaults delete "$LIB/Preferences/$BUNDLE_ID" >/dev/null 2>&1 || true
fi

failed=0
for p in "${targets[@]}"; do
  if [ -e "$p" ] && ! rm -rf "$p" 2>/dev/null; then
    echo "Couldn't remove: ${p/#$HOME/~}" >&2
    failed=1
  fi
done
if [ "$KEEP_DATA" != 1 ] && [ -d "$DATA" ]; then rmdir "$DATA" 2>/dev/null || true; fi

if [ "$failed" = 1 ]; then
  echo "Some items couldn't be removed (see above). Check their permissions and run this again." >&2
  exit 1
fi
echo "Workbench is uninstalled."
