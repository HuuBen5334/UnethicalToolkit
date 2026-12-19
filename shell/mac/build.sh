#!/usr/bin/env bash
# Build Workbench.app (universal: Apple silicon + Intel) and dist/Workbench-mac.zip.
#
#   shell/mac/build.sh             build into shell/mac/build/ and shell/mac/dist/
#   shell/mac/build.sh --install   also copy the app to ~/Applications (asks nothing, but
#                                  refuses to replace a Workbench.app with another bundle id
#                                  unless --force is given too)
#
# Needs Xcode (or the Command Line Tools), python3 and curl. Environment:
#   WORKBENCH_VERSION   version for Info.plist (default 0.0.0; CI passes the tag without "v")
#   CI                  when set, a tool whose web page isn't built (web/dist) is an error
#
# The app bundles: the shell, uv (pinned below, checked against its SHA-256), the tools
# from ../../tools (without tests and dev files; a tool's web/ only as its built web/dist),
# LICENSE and THIRD_PARTY.md. Tools set up their Python environment on first launch.
set -euo pipefail

INSTALL=0 FORCE=0
for a in "$@"; do
  case "$a" in
    --install) INSTALL=1 ;;
    --force) FORCE=1 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
TOOLS="$ROOT/tools"
BUILD="$HERE/build"
APP="$BUILD/Workbench.app"
DIST="$HERE/dist"
VERSION="${WORKBENCH_VERSION:-0.0.0}"
BUNDLE_ID="io.github.huuben5334.workbench"
MIN_MACOS="14.0"  # the tools' pinned wheels (numpy, lxml…) need macOS 14+

# uv (Astral, MIT/Apache-2.0). To update: change UV_VERSION and paste the hashes from
# https://github.com/astral-sh/uv/releases/download/<version>/uv-<target>.tar.gz.sha256
UV_VERSION="0.13.17"
UV_SHA256_aarch64="12d7e5283a4107716389940d8b7b9eff3e5e8152edf3cf51b26d3a7b6736b4ab"
UV_SHA256_x86_64="eb37547e938896bcaa35fb0d7e52b41cb5f62cf4e41f5ea5cc676216e8ef25ff"

PY="$(command -v python3)"
[[ "$VERSION" =~ ^[0-9]+(\.[0-9]+){0,2}$ ]] || { echo "WORKBENCH_VERSION must look like 1.2.3, got: $VERSION" >&2; exit 1; }
[ -d "$TOOLS" ] || { echo "no tools folder: $TOOLS" >&2; exit 1; }

echo "==> Workbench $VERSION"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/bin" "$BUILD/obj" "$DIST"

# 1. The shell, for both architectures.
for arch in arm64 x86_64; do
  echo "==> swiftc ($arch)"
  swiftc -O -target "$arch-apple-macos$MIN_MACOS" -o "$BUILD/obj/Workbench-$arch" "$HERE/Workbench.swift"
done
lipo -create -output "$APP/Contents/MacOS/Workbench" "$BUILD/obj/Workbench-arm64" "$BUILD/obj/Workbench-x86_64"

# 2. uv, both architectures, checked, then made universal.
UVDL="$BUILD/uv-$UV_VERSION"
mkdir -p "$UVDL"
for target in aarch64 x86_64; do
  tgz="$UVDL/uv-$target-apple-darwin.tar.gz"
  want_var="UV_SHA256_$target"; want="${!want_var}"
  if [ ! -f "$tgz" ] || [ "$(shasum -a 256 "$tgz" | cut -d' ' -f1)" != "$want" ]; then
    echo "==> download uv $UV_VERSION ($target)"
    curl -fsSL --retry 3 -o "$tgz" \
      "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$target-apple-darwin.tar.gz"
  fi
  got="$(shasum -a 256 "$tgz" | cut -d' ' -f1)"
  if [ "$got" != "$want" ]; then
    echo "uv $target: SHA-256 mismatch (got $got, want $want)" >&2; rm -f "$tgz"; exit 1
  fi
  rm -rf "$UVDL/$target" && mkdir -p "$UVDL/$target"
  tar -xzf "$tgz" -C "$UVDL/$target"
done
lipo -create -output "$APP/Contents/Resources/bin/uv" \
  "$UVDL/aarch64/uv-aarch64-apple-darwin/uv" "$UVDL/x86_64/uv-x86_64-apple-darwin/uv"
chmod 755 "$APP/Contents/Resources/bin/uv"

# 3. The tools: no tests, dev files, caches or envs; a tool's web/ only as its built dist.
echo "==> tools"
mkdir -p "$APP/Contents/Resources/tools"
for t in "$TOOLS"/*/; do
  t="${t%/}"; id="$(basename "$t")"
  [ -f "$t/tool.json" ] || { echo "   skip $id (no tool.json)"; continue; }
  excludes=(--exclude 'tests/' --exclude 'test/' --exclude 'requirements-dev.txt' --exclude '__pycache__/'
            --exclude '*.pyc' --exclude '.pytest_cache/' --exclude '.venv/' --exclude 'venv/'
            --exclude 'node_modules/' --exclude '.DS_Store' --exclude '.env*' --exclude '*.local'
            --exclude '.git*' --exclude '.ruff_cache/' --exclude '.mypy_cache/')
  if [ -f "$t/web/package.json" ]; then
    if [ -f "$t/web/dist/index.html" ]; then
      excludes+=(--include 'web/' --include 'web/dist/' --include 'web/dist/**' --exclude 'web/**')
    elif [ -n "${CI:-}" ]; then
      echo "$id: web/dist is missing; build the page first (npm ci && npm run build in $id/web)" >&2; exit 1
    else
      echo "   WARNING: $id: web/dist is missing, its page won't load (npm ci && npm run build in tools/$id/web)" >&2
      excludes+=(--exclude 'web/')
    fi
  fi
  rsync -a "${excludes[@]}" "$t/" "$APP/Contents/Resources/tools/$id/"
  echo "   $id ($(du -sh "$APP/Contents/Resources/tools/$id" | cut -f1))"
done
for f in LICENSE THIRD_PARTY.md; do
  if [ -f "$ROOT/$f" ]; then cp "$ROOT/$f" "$APP/Contents/Resources/"; else echo "   WARNING: $f missing" >&2; fi
done

# 4. Icon.
iconset="$BUILD/obj/AppIcon.iconset"; rm -rf "$iconset"; mkdir -p "$iconset"
for sz in 16 32 128 256 512; do
  sips -z $sz $sz "$HERE/workbench.png" --out "$iconset/icon_${sz}x${sz}.png" >/dev/null
  sips -z $((sz*2)) $((sz*2)) "$HERE/workbench.png" --out "$iconset/icon_${sz}x${sz}@2x.png" >/dev/null
done
iconutil -c icns "$iconset" -o "$APP/Contents/Resources/AppIcon.icns"

# 5. Info.plist, with "Open With → Workbench" for every extension in the tools' "opens".
# Alternate rank: Workbench is offered, but never becomes the default app.
DOCTYPES="$("$PY" -I - "$APP/Contents/Resources/tools" <<'PY'
import json, sys
from pathlib import Path
from xml.sax.saxutils import escape

UTI = {"pdf": "com.adobe.pdf", "png": "public.png", "jpg": "public.jpeg", "jpeg": "public.jpeg",
       "txt": "public.plain-text", "md": "net.daringfireball.markdown",
       "docx": "org.openxmlformats.wordprocessingml.document", "html": "public.html",
       # Media (the Media Extractor converter). Types that macOS does not declare fall back
       # to a bare extension below.
       "mp4": "public.mpeg-4", "m4v": "com.apple.m4v-video", "mov": "com.apple.quicktime-movie",
       "avi": "public.avi", "mpg": "public.mpeg", "mpeg": "public.mpeg", "3gp": "public.3gpp",
       "mts": "public.avchd-mpeg-2-transport-stream", "m2ts": "public.avchd-mpeg-2-transport-stream",
       "mp3": "public.mp3", "m4a": "com.apple.m4a-audio", "aac": "public.aac-audio",
       "wav": "com.microsoft.waveform-audio", "aif": "public.aiff-audio", "aiff": "public.aiff-audio",
       "caf": "com.apple.coreaudio-format", "flac": "org.xiph.flac", "webm": "org.webmproject.webm",
       "mkv": "org.matroska.mkv"}
manifests = []
for f in sorted(Path(sys.argv[1]).glob("*/tool.json")):
    try:
        m = json.loads(f.read_text(encoding="utf-8"))
        manifests.append((int(m.get("order", 100)), str(m.get("name", "")), m.get("opens") or []))
    except (OSError, ValueError, TypeError) as e:
        print(f"warning: skipping {f}: {e}", file=sys.stderr)
types = {}  # UTI or bare extension -> name
for _, _, opens in sorted(manifests, key=lambda t: t[:2]):
    for ext in opens:
        ext = str(ext).strip(". ").lower()
        if ext:
            types.setdefault(UTI.get(ext, "." + ext), f"{ext.upper()} document")
for key, name in types.items():
    match = (f"<key>CFBundleTypeExtensions</key><array><string>{escape(key[1:])}</string></array>"
             if key.startswith(".") else f"<key>LSItemContentTypes</key><array><string>{key}</string></array>")
    print(f"    <dict><key>CFBundleTypeName</key><string>{escape(name)}</string>"
          f"<key>CFBundleTypeRole</key><string>Editor</string>"
          f"<key>LSHandlerRank</key><string>Alternate</string>{match}</dict>")
PY
)"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Workbench</string>
  <key>CFBundleDisplayName</key><string>Workbench</string>
  <key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
  <key>CFBundleExecutable</key><string>Workbench</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>${VERSION}</string>
  <key>CFBundleVersion</key><string>${VERSION}</string>
  <key>LSMinimumSystemVersion</key><string>${MIN_MACOS}</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.utilities</string>
  <key>NSHumanReadableCopyright</key><string>Licensed under the GNU AGPL v3.0.</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSSupportsAutomaticTermination</key><false/>
  <key>NSSupportsSuddenTermination</key><false/>
  <!-- Tools are served on 127.0.0.1/localhost over plain http. -->
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>CFBundleDocumentTypes</key><array>
${DOCTYPES}
  </array>
</dict></plist>
EOF
plutil -lint -s "$APP/Contents/Info.plist"

# 6. Ad-hoc signature (no Apple Developer ID: users approve the app once, see README).
echo "==> codesign (ad-hoc)"
xattr -cr "$APP"
codesign --force -s - "$APP/Contents/Resources/bin/uv"
codesign --force --deep -s - "$APP"
codesign --verify --deep --strict "$APP"

# 7. The zip for the release.
rm -f "$DIST/Workbench-mac.zip"
ditto -c -k --keepParent "$APP" "$DIST/Workbench-mac.zip"
echo "==> $(lipo -archs "$APP/Contents/MacOS/Workbench") / uv: $(lipo -archs "$APP/Contents/Resources/bin/uv")"
echo "==> app $(du -sh "$APP" | cut -f1), zip $(du -h "$DIST/Workbench-mac.zip" | cut -f1): $DIST/Workbench-mac.zip"

# 8. Optional: install into ~/Applications.
if [ "$INSTALL" = 1 ]; then
  dest="$HOME/Applications/Workbench.app"
  if [ -d "$dest" ] && [ "$FORCE" != 1 ]; then
    have="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$dest/Contents/Info.plist" 2>/dev/null || true)"
    if [ "$have" != "$BUNDLE_ID" ]; then
      echo "$dest is another app ($have); not replacing it. Use --install --force to replace it." >&2; exit 1
    fi
  fi
  mkdir -p "$HOME/Applications"
  rm -rf "$dest"
  ditto "$APP" "$dest"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$dest" || true
  echo "==> installed: $dest"
fi
