#!/bin/bash
# Build PaperLibrary.app and install it to ~/Applications (or to $DEST).
# Built and signed outside iCloud: iCloud folders re-add FinderInfo and break the signature.
set -e
cd "$(dirname "$0")"

# Prefer Homebrew Python 3.13 (Tk 9): Tk 8.6.12 drops clicks on macOS. Override: PYTHON=… VENV=…
if [ -z "$PYTHON" ] && [ -x /opt/homebrew/bin/python3.13 ] \
        && /opt/homebrew/bin/python3.13 -c "import tkinter" 2>/dev/null; then
    PYTHON=/opt/homebrew/bin/python3.13; VENV="${VENV:-.venv313}"
fi
PYTHON="${PYTHON:-python3}"; VENV="${VENV:-.venv}"
if [ ! -d "$VENV" ]; then
    "$PYTHON" -m venv "$VENV"
fi
./$VENV/bin/python -m pip install --quiet --upgrade pip
./$VENV/bin/python -m pip install --quiet PyMuPDF certifi anthropic pyinstaller pyobjc-framework-Quartz

WORK="${TMPDIR:-/tmp}/paperlibrary_build"
OUT="${TMPDIR:-/tmp}/paperlibrary_dist"
rm -rf "$WORK" "$OUT"

./$VENV/bin/pyinstaller \
    --name PaperLibrary \
    --windowed \
    --noconfirm \
    --clean \
    --workpath "$WORK" \
    --distpath "$OUT" \
    --osx-bundle-identifier com.paperlibrary.app \
    --icon assets/PaperLibrary.icns \
    --hidden-import fitz \
    --hidden-import certifi \
    --collect-submodules anthropic \
    launcher.py

APP="$OUT/PaperLibrary.app"
VERSION=$(./$VENV/bin/python -c "import paperlib; print(paperlib.__version__)")
for key in CFBundleShortVersionString CFBundleVersion; do
    /usr/libexec/PlistBuddy -c "Set :$key $VERSION" "$APP/Contents/Info.plist" 2>/dev/null \
        || /usr/libexec/PlistBuddy -c "Add :$key string $VERSION" "$APP/Contents/Info.plist"
done
# Homebrew's Python only runs on the macOS it was built for, or later: say so instead of crashing.
MINOS=$(find "$APP" -type f \( -name '*.so' -o -name '*.dylib' -o -name Python \) \
    -exec vtool -show-build {} \; 2>/dev/null | awk '/minos/{print $2}' | sort -V | tail -1)
if [ -n "$MINOS" ]; then
    /usr/libexec/PlistBuddy -c "Add :LSMinimumSystemVersion string $MINOS" "$APP/Contents/Info.plist" \
        2>/dev/null || /usr/libexec/PlistBuddy -c "Set :LSMinimumSystemVersion $MINOS" "$APP/Contents/Info.plist"
fi
# Opt out of App Nap (it delayed the first click after switching back).
/usr/libexec/PlistBuddy -c "Add :NSAppSleepDisabled bool true" "$APP/Contents/Info.plist" \
    2>/dev/null || /usr/libexec/PlistBuddy -c "Set :NSAppSleepDisabled true" "$APP/Contents/Info.plist"
# Double-clicking a .paperlib export (File → Export Papers…) opens it here, to import.
PL="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Delete :CFBundleDocumentTypes" "$PL" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes array" \
    -c "Add :CFBundleDocumentTypes:0 dict" \
    -c "Add :CFBundleDocumentTypes:0:CFBundleTypeName string PaperLibrary Export" \
    -c "Add :CFBundleDocumentTypes:0:CFBundleTypeRole string Viewer" \
    -c "Add :CFBundleDocumentTypes:0:LSHandlerRank string Owner" \
    -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions array" \
    -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions:0 string paperlib" "$PL"
# Strip detritus and sign while still outside iCloud. An ad-hoc signature ("-") makes every build a
# new app to macOS, which then asks for folder access again; with a certificate named $SIGN_NAME in
# the keychain (self-signed is enough) the permission stays. Override: SIGN_ID=… ("-" = ad-hoc).
SIGN_NAME="PaperLibrary Local Signing"
if [ -z "$SIGN_ID" ]; then
    SIGN_ID=$(security find-identity -p codesigning 2>/dev/null \
        | awk -v n="\"$SIGN_NAME\"" 'index($0, n) {print $2; exit}')
fi
SIGN_ID="${SIGN_ID:--}"
find "$APP" \( -name '.DS_Store' -o -name '._*' \) -delete 2>/dev/null || true
xattr -cr "$APP" || true
codesign --remove-signature "$APP" 2>/dev/null || true
for try in 1 2 3; do                 # the keychain now and then fails once among hundreds of files
    codesign --force --deep -s "$SIGN_ID" "$APP" && break
    [ "$try" = 3 ] && { echo "Signing failed; the installed app was not changed."; exit 1; }
    sleep 2
done
codesign -v --strict "$APP" && echo "Signature valid ($([ "$SIGN_ID" = - ] && echo ad-hoc || echo "certificate"))."

DEST="${DEST:-$HOME/Applications}"
mkdir -p "$DEST"
rm -rf "$DEST/PaperLibrary.app"
cp -R "$APP" "$DEST/PaperLibrary.app"
rm -rf "$WORK" "$OUT" build dist PaperLibrary.spec

echo
echo "Installed: $DEST/PaperLibrary.app (version $VERSION)"
echo "Open it from there (or drag it into the Dock / /Applications)."
echo "On first launch it will ask you to pick your papers folder."
