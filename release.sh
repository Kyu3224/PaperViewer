#!/bin/bash
# Build a downloadable disk image of PaperLibrary.app; with --upload, publish it on GitHub Releases
# under the tag v<version>. Does not touch the copy in ~/Applications.
set -euo pipefail
cd "$(dirname "$0")"

UPLOAD=0
case "${1:-}" in
    "") ;;
    --upload) UPLOAD=1 ;;
    *) echo "usage: $0 [--upload]"; exit 2 ;;
esac

VERSION=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' paperlib/__init__.py)
TAG="v$VERSION"
SOURCES=(paperlib launcher.py assets)

if [ "$UPLOAD" = 1 ]; then          # fail before the slow part
    command -v gh >/dev/null || { echo "GitHub CLI missing: brew install gh && gh auth login"; exit 1; }
    gh auth status >/dev/null 2>&1 || { echo "Not signed in: gh auth login"; exit 1; }
    git ls-remote --exit-code --tags origin "$TAG" >/dev/null \
        || { echo "Tag $TAG is not on GitHub: git tag -a $TAG -m \"PaperLibrary $VERSION\" && git push origin $TAG"; exit 1; }
    if ! git diff --quiet "$TAG" -- "${SOURCES[@]}" \
            || [ -n "$(git status --porcelain -- "${SOURCES[@]}")" ]; then
        echo "The app's source differs from $TAG: commit it under a new version first."; exit 1
    fi
fi

TMP=$(mktemp -d)                    # outside iCloud, which would break the signature
MNT="$TMP/mnt"
trap 'hdiutil detach "$MNT" -quiet 2>/dev/null || true; rm -rf "$TMP"' EXIT

mkdir "$TMP/image"
SIGN_ID=- DEST="$TMP/image" ./build_app.sh        # the local certificate is for this Mac only
APP="$TMP/image/PaperLibrary.app"
ARCH=$(lipo -archs "$APP/Contents/MacOS/PaperLibrary" | tr ' ' '-')
MINOS=$(/usr/libexec/PlistBuddy -c "Print :LSMinimumSystemVersion" "$APP/Contents/Info.plist")
ln -s /Applications "$TMP/image/Applications"
cp LICENSE "$TMP/image/LICENSE.txt"            # AGPL-3.0, travels with the app

mkdir -p release
DMG="release/PaperLibrary-$VERSION-macOS-$ARCH.dmg"
hdiutil create -volname "PaperLibrary $VERSION" -srcfolder "$TMP/image" -fs HFS+ \
    -format UDZO -ov -quiet "$TMP/out.dmg"

# Check what people will actually download.
mkdir "$MNT"
hdiutil attach "$TMP/out.dmg" -mountpoint "$MNT" -nobrowse -readonly -quiet
codesign -v --strict "$MNT/PaperLibrary.app"
[ "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' \
    "$MNT/PaperLibrary.app/Contents/Info.plist")" = "$VERSION" ]
hdiutil detach "$MNT" -quiet
mv -f "$TMP/out.dmg" "$DMG"
SHA=$(shasum -a 256 "$DMG" | cut -d' ' -f1)

NOTES="release/notes-$VERSION.md"
{
    awk -v v="$VERSION" '/^## /{on = ($2 == v); next} on' CHANGELOG.md
    cat <<END

### Install

1. Download \`$(basename "$DMG")\` (macOS $MINOS or later, $ARCH), open it and drag PaperLibrary to Applications.
2. The app is not notarized by Apple, so macOS blocks it the first time: open it once, then System Settings → Privacy & Security → **Open Anyway**.
3. On first launch, pick your papers folder (one sub-folder per category).

SHA-256: \`$SHA\`
END
} > "$NOTES"
echo
echo "Built $DMG ($(du -h "$DMG" | cut -f1 | tr -d ' '))"

if [ "$UPLOAD" = 1 ]; then
    if gh release view "$TAG" >/dev/null 2>&1; then
        gh release upload "$TAG" "$DMG" --clobber
        gh release edit "$TAG" --notes-file "$NOTES"
    else
        gh release create "$TAG" "$DMG" --verify-tag --title "PaperLibrary $VERSION" \
            --notes-file "$NOTES"
    fi
fi
