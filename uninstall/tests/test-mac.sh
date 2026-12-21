#!/bin/bash
# Tests uninstall-mac.sh against throwaway installs (a fake HOME and app folders in a
# temp dir; the real ones are never read or changed). Run: bash uninstall/tests/test-mac.sh

set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
U="$HERE/../uninstall-mac.sh"
T="$(mktemp -d)"
trap 'kill $FAKE_PID 2>/dev/null; rm -rf "$T"' EXIT
FAKE_PID=
fails=0

ok()   { echo "ok    $1"; }
fail() { echo "FAIL  $1"; fails=$((fails + 1)); }
check() { if eval "$2"; then ok "$1"; else fail "$1"; fi; }

plist() { printf '%s' "$1" | plutil -convert xml1 -o - -- -; }

# A Workbench install as the app leaves it, plus things that must survive.
make_install() {
  local R="$1" H="$1/home" L="$1/home/Library"
  mkapp() {
    mkdir -p "$1/Contents/MacOS"
    printf '<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleIdentifier</key><string>%s</string></dict></plist>' "$2" > "$1/Contents/Info.plist"
    # exec -a keeps the app's path as the process name, the way a real app shows up to pgrep.
    printf '%s\n' '#!/bin/bash' 'exec -a "$0" sleep 300' > "$1/Contents/MacOS/Workbench"; chmod +x "$1/Contents/MacOS/Workbench"
  }
  mkapp "$R/Applications/Workbench.app" io.github.huuben5334.workbench
  mkapp "$H/Applications/Workbench copy.app" io.github.huuben5334.workbench
  mkapp "$H/Applications/Other.app" com.example.other          # another app: must survive
  mkdir -p "$R/Applications/.Workbench-update-9.9.9/Workbench.app"
  local D="$L/Application Support/Workbench"
  mkdir -p "$D"/{bin,cache/uv,python/cpython,envs/doc-chat/bin,data/doc-chat,data/image-tools/models}
  echo docs > "$D/data/doc-chat/library.db"
  echo model > "$D/data/image-tools/models/m.onnx"
  echo x > "$D/.stamp"
  mkdir -p "$L/Logs/Workbench" "$L/Caches/io.github.huuben5334.workbench" "$L/WebKit/io.github.huuben5334.workbench" \
    "$L/HTTPStorages/io.github.huuben5334.workbench" "$L/Saved Application State/io.github.huuben5334.workbench.savedState" \
    "$L/Preferences" "$H/Downloads" "$R/tmp"
  echo log > "$L/Logs/Workbench/doc-chat.log"
  echo c > "$L/HTTPStorages/io.github.huuben5334.workbench.binarycookies"
  # Plain files, not `defaults write`: cfprefsd drops writes to a */Library/Preferences
  # path under the system temp folder.
  plist '{"selectedTool":"doc-chat"}' > "$L/Preferences/io.github.huuben5334.workbench.plist"
  plist '{"key":"value"}' > "$L/Preferences/com.example.other.plist"   # must survive
  echo mine > "$H/Downloads/Holiday clip.gif"                       # the user's file: must survive
  echo z > "$R/tmp/Workbench-update-ABC.zip"
}

run_in() {  # run_in DIR args...
  local R="$1"; shift
  HOME="$R/home" TMPDIR="$R/tmp" WORKBENCH_APP_DIRS="$R/Applications $R/home/Applications" bash "$U" "$@"
}

survivors_ok() {  # what must outlive any uninstall; names any that's missing
  local R="$1" f missing=0
  for f in "$R/home/Downloads/Holiday clip.gif" "$R/home/Applications/Other.app/Contents/Info.plist" \
           "$R/home/Library/Preferences/com.example.other.plist"; do
    [ -f "$f" ] || { echo "      missing: ${f#$R/}"; missing=1; }
  done
  [ "$missing" = 0 ]
}

workbench_gone() {
  local R="$1" L="$1/home/Library"
  ! ls -d "$R/Applications/Workbench.app" "$R/home/Applications/Workbench copy.app" "$R/Applications/.Workbench-update-"* \
    "$L/Logs/Workbench" "$L/Preferences/io.github.huuben5334.workbench.plist" "$L/Caches/io.github.huuben5334.workbench" \
    "$L/WebKit/io.github.huuben5334.workbench" "$L/HTTPStorages/io.github.huuben5334.workbench"* \
    "$L/Saved Application State/io.github.huuben5334.workbench.savedState" "$R/tmp/Workbench-update-"* >/dev/null 2>&1
}

count() { find "$1" | wc -l | tr -d ' '; }

bash -n "$U" && ok "script parses" || fail "script parses"

A="$T/a"; make_install "$A"; before="$(count "$A")"
out="$(run_in "$A" --dry-run)"; code=$?
check "dry run exits 0" '[ $code = 0 ]'
check "dry run lists both Workbench apps" 'grep -q "Workbench.app" <<<"$out" && grep -q "Workbench copy.app" <<<"$out"'
check "dry run doesn't list another app" '! grep -q "Other.app" <<<"$out"'
check "dry run removes nothing" '[ "$(count "$A")" = "$before" ]'

run_in "$A" </dev/null >/dev/null 2>&1; code=$?
check "without a terminal and --yes it refuses" '[ $code = 1 ] && [ "$(count "$A")" = "$before" ]'

"$A/Applications/Workbench.app/Contents/MacOS/Workbench" & FAKE_PID=$!
run_in "$A" --yes >/dev/null 2>&1; code=$?
check "with Workbench running it refuses and removes nothing" '[ $code = 1 ] && [ "$(count "$A")" = "$before" ]'
kill $FAKE_PID 2>/dev/null; wait $FAKE_PID 2>/dev/null; FAKE_PID=

run_in "$A" --keep-data --yes >/dev/null; code=$?
D="$A/home/Library/Application Support/Workbench"
check "--keep-data exits 0" '[ $code = 0 ]'
check "--keep-data removes Workbench" 'workbench_gone "$A"'
check "--keep-data keeps the tools data" '[ -f "$D/data/doc-chat/library.db" ] && [ -f "$D/data/image-tools/models/m.onnx" ]'
check "--keep-data removes the rest of the data folder" '[ "$(ls -A "$D")" = data ]'
check "--keep-data leaves other files alone" 'survivors_ok "$A"'

B="$T/b"; make_install "$B"
run_in "$B" --yes >/dev/null; code=$?
check "full uninstall exits 0" '[ $code = 0 ]'
check "full uninstall removes Workbench" 'workbench_gone "$B"'
check "full uninstall removes the data folder" '[ ! -e "$B/home/Library/Application Support/Workbench" ]'
check "full uninstall leaves other files alone" 'survivors_ok "$B"'

out="$(run_in "$B" --yes)"; code=$?
check "a second run finds nothing" '[ $code = 0 ] && grep -q "nothing to remove" <<<"$out"'

run_in "$B" --nope >/dev/null 2>&1; code=$?
check "an unknown option is refused" '[ $code = 2 ]'

echo
if [ "$fails" = 0 ]; then echo "All uninstaller tests passed."; else echo "$fails failed."; exit 1; fi
