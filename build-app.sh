#!/bin/zsh
set -eu
cd "${0:A:h}"
./setup-medcore.sh
build_dir="${TMPDIR:-/tmp}/screenlens-native-build"
if [[ -z "${DEVELOPER_DIR:-}" && -d /Applications/Xcode.app/Contents/Developer ]]; then
    export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer
fi
# Pinned MedCore 1286630 fails Swift 6.4 region-isolation on Xcode 27. Prefer 26.6 when present.
if [[ -z "${VLENS_KEEP_XCODE:-}" && -d /Applications/Xcode-26.6.app/Contents/Developer ]]; then
    swift_version="$(swift --version 2>/dev/null || true)"
    if [[ "$swift_version" == *"Swift version 6.4"* ]]; then
        export DEVELOPER_DIR=/Applications/Xcode-26.6.app/Contents/Developer
    fi
fi
swift build --disable-keychain --scratch-path "$build_dir" -c "${CONFIGURATION:-release}" \
    -Xlinker -rpath -Xlinker '@executable_path/../Frameworks'
artifact="$PWD/dist/V-Lens.app"
legacy_artifact="$PWD/dist/ClassroomLens.app"
# File Provider may add FinderInfo while codesign is working. Even if the
# build cache is synced, sign in a fresh, local per-user directory.
stage="$(mktemp -d "$(getconf DARWIN_USER_TEMP_DIR)/screenlens.XXXXXXXX")"
trap 'rm -rf "$stage"' EXIT
app="$stage/V-Lens.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp -R Resources/Localization/*.lproj "$app/Contents/Resources/"
cp Assets/AppIcon.icns "$app/Contents/Resources/AppIcon.icns"
cp "$build_dir/${CONFIGURATION:-release}/ClassroomLens" "$app/Contents/MacOS/V-Lens"
ditto UniversalCongress "$app/Contents/Resources/UniversalCongress"
find "$app/Contents/Resources/UniversalCongress" -name '__pycache__' -type d -prune -exec rm -rf {} +
products="$build_dir/${CONFIGURATION:-release}"
mkdir -p "$app/Contents/Frameworks" "$app/Contents/Resources/MeetingService"
for framework in LiveKitWebRTC RustLiveKitFFI; do
    ditto "$products/$framework.framework" "$app/Contents/Frameworks/$framework.framework"
    xattr -cr "$app/Contents/Frameworks/$framework.framework"
    codesign --force --sign - "$app/Contents/Frameworks/$framework.framework"
done
ditto "$products/LiveKit_LiveKit.bundle" "$app/Contents/Resources/LiveKit_LiveKit.bundle"
ditto "$products/MedCore_MedCoreCore.bundle" "$app/Contents/Resources/MedCore_MedCoreCore.bundle"
cp Checks/meeting_integration.py "$app/Contents/Resources/MeetingService/"
cp MeetingService/{*.py,*.command,requirements.txt,README.md} "$app/Contents/Resources/MeetingService/"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>V-Lens</string>
<key>CFBundleIdentifier</key><string>local.classroomlens.app</string>
<key>CFBundleIconFile</key><string>AppIcon</string>
<key>CFBundleShortVersionString</key><string>1.0.2</string>
<key>CFBundleVersion</key><string>43</string>
<key>CFBundleLocalizations</key><array><string>zh-Hans</string><string>zh-Hant</string><string>en</string></array>
<key>CFBundleDisplayName</key><string>V-Lens</string>
<key>CFBundleName</key><string>V-Lens</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSCameraUsageDescription</key><string>用于实时显示课堂摄像头画面。</string>
<key>NSAppleEventsUsageDescription</key><string>将用户导入的 Pages 和 Numbers 文件转换为可编辑课堂笔记。</string>
<key>NSSpeechRecognitionUsageDescription</key><string>在本机将课堂声音转录为笔记或实时字幕。</string>
<key>NSMicrophoneUsageDescription</key><string>用于录制课堂声音、口述笔记和实时字幕。手动开启共享后，可将麦克风声音发送到已配对的字幕接收端。</string>
<key>NSCameraUseContinuityCameraDeviceType</key><true/>
<key>NSLocalNetworkUsageDescription</key><string>发现并连接同一网络内的课堂扩屏设备。</string>
<key>NSBonjourServices</key><array><string>_classroom-lens._tcp</string><string>_classroom-lens._udp</string><string>_lens-video._tcp</string><string>_screenlens._tcp</string><string>_screenlens-cam._tcp</string></array>
<key>CFBundleURLTypes</key><array><dict><key>CFBundleURLName</key><string>local.classroomlens.notes</string><key>CFBundleURLSchemes</key><array><string>classroomlens</string></array></dict></array>
<key>CFBundleDocumentTypes</key><array><dict><key>CFBundleTypeName</key><string>课堂图片</string><key>CFBundleTypeRole</key><string>Viewer</string><key>LSHandlerRank</key><string>Alternate</string><key>LSItemContentTypes</key><array><string>public.png</string><string>public.jpeg</string><string>public.tiff</string><string>public.heic</string></array></dict></array>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
xattr -cr "$app"
codesign --force --sign - "$app"
mkdir -p "$PWD/dist"
ditto --norsrc "$app" "$artifact"
ditto --norsrc "$app" "$legacy_artifact"
xattr -cr "$artifact"
xattr -cr "$legacy_artifact"
codesign --verify --deep --strict "$app"
# File Provider may attach FinderInfo to framework directories under Documents.
# Archive from the verified native stage to preserve a portable signed release.
ditto -c -k --norsrc --noextattr --keepParent "$app" "$PWD/dist/V-Lens-Mac-1.0.2.zip"
ditto -c -k --norsrc --noextattr --keepParent "$app" "$PWD/dist/ClassroomLens-Mac-1.0.2.zip"
for bundle in "$artifact" "$legacy_artifact" "$artifact"/Contents/Frameworks/*.framework "$artifact"/Contents/Resources/*.bundle; do
    xattr -d com.apple.FinderInfo "$bundle" 2>/dev/null || true
done
printf '%s\n' "$artifact" "$legacy_artifact" "$PWD/dist/V-Lens-Mac-1.0.2.zip"
