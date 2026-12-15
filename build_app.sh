#!/bin/bash
# Build a standalone PaperLibrary.app with PyInstaller and install it to
# ~/Applications.
#
# IMPORTANT: this papers folder lives on an iCloud-synced location (Desktop),
# and macOS keeps re-attaching com.apple.FinderInfo there, which invalidates a
# code signature. So we BUILD and SIGN in a temporary directory outside iCloud
# and then copy the finished, signed .app to ~/Applications (not synced), where
# the signature stays valid and the app double-clicks cleanly.
#
# On first launch the app asks which folder holds your PDFs (it remembers the
# choice), so it works no matter where the .app itself lives.
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi
./.venv/bin/python -m pip install --quiet --upgrade pip
./.venv/bin/python -m pip install --quiet PyMuPDF certifi anthropic pyinstaller

WORK="${TMPDIR:-/tmp}/paperlibrary_build"
OUT="${TMPDIR:-/tmp}/paperlibrary_dist"
rm -rf "$WORK" "$OUT"

./.venv/bin/pyinstaller \
    --name PaperLibrary \
    --windowed \
    --noconfirm \
    --clean \
    --workpath "$WORK" \
    --distpath "$OUT" \
    --osx-bundle-identifier com.paperlibrary.app \
    --hidden-import fitz \
    --hidden-import certifi \
    --collect-submodules anthropic \
    launcher.py

APP="$OUT/PaperLibrary.app"
# Opt out of App Nap: when the app sits in the background macOS throttles
# its event loop, and coming back to it (activation + first click) lagged by
# up to ~2 s in click logs.
/usr/libexec/PlistBuddy -c "Add :NSAppSleepDisabled bool true" "$APP/Contents/Info.plist" \
    2>/dev/null || /usr/libexec/PlistBuddy -c "Set :NSAppSleepDisabled true" "$APP/Contents/Info.plist"
# Strip detritus and ad-hoc sign while still outside iCloud.
find "$APP" \( -name '.DS_Store' -o -name '._*' \) -delete 2>/dev/null || true
xattr -cr "$APP" || true
codesign --remove-signature "$APP" 2>/dev/null || true
codesign --force --deep -s - "$APP"
codesign -v --strict "$APP" && echo "Signature valid."

DEST="$HOME/Applications"
mkdir -p "$DEST"
rm -rf "$DEST/PaperLibrary.app"
cp -R "$APP" "$DEST/PaperLibrary.app"
rm -rf "$WORK" "$OUT" build dist PaperLibrary.spec

echo
echo "Installed: $DEST/PaperLibrary.app"
echo "Open it from ~/Applications (or drag it into the Dock / /Applications)."
echo "On first launch it will ask you to pick your papers folder."
