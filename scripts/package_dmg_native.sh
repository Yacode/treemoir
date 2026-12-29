#!/bin/bash
# Build the distributable Treemoir 3.0.1 UDZO DMG from dist/Treemoir.app.
# Output: dist/Treemoir-<version>.dmg + dist/Treemoir-<version>.dmg.sha256
# Does not touch other dist/*.dmg files and never installs to /Applications.
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
APP="$ROOT/dist/Treemoir.app"
DIST="$ROOT/dist"
if [ ! -d "$APP" ]; then
  echo "missing $APP; run scripts/build_native.sh first" >&2
  exit 1
fi
VERSION=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP/Contents/Info.plist")
BUILD=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$APP/Contents/Info.plist")
BUNDLE_ID=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")
if [ "$BUNDLE_ID" != "com.treemoir.app" ]; then
  echo "unexpected bundle id: $BUNDLE_ID (expected com.treemoir.app)" >&2
  exit 1
fi
DMG="$DIST/Treemoir-${VERSION}.dmg"
SHA="$DMG.sha256"
STAGE=$(mktemp -d "${TMPDIR:-/private/tmp}/treemoir-dmg.XXXXXX")
MOUNT_POINT=""
cleanup() {
  if [ -n "$MOUNT_POINT" ] && [ -d "$MOUNT_POINT" ]; then
    hdiutil detach "$MOUNT_POINT" -quiet 2>/dev/null || true
  fi
  rm -rf "$STAGE"
}
trap cleanup EXIT

echo "[dmg] verify app bundle"
codesign --verify --deep --strict "$APP"
APP_SIZE=$(du -sh "$APP" | awk '{print $1}')
echo "[dmg] app: ${VERSION} (build ${BUILD}), ${APP_SIZE}, bundle id ${BUNDLE_ID}"

for doc in USER_GUIDE.md RELEASE_NOTES.md CHANGELOG.md LICENSE THIRD_PARTY_NOTICES.md; do
  if [ ! -f "$ROOT/$doc" ]; then
    echo "missing required document: $ROOT/$doc" >&2
    exit 1
  fi
done

STAGE="$STAGE/Treemoir ${VERSION}"
mkdir -p "$STAGE"
cp -cR "$APP" "$STAGE/Treemoir.app"
ln -s /Applications "$STAGE/Applications"
for doc in USER_GUIDE.md RELEASE_NOTES.md CHANGELOG.md LICENSE THIRD_PARTY_NOTICES.md; do
  cp "$ROOT/$doc" "$STAGE/$doc"
done

cat > "$STAGE/安装与使用说明.txt" <<EOF
Treemoir ${VERSION}（build ${BUILD}）· macOS 安装与使用说明
============================================================
适用：macOS 14.7 及以上 · Apple Silicon（M 系列）Mac
Slogan：Every chat leaves a ring. · 你的本地微信记忆库

一、安装
1. 把「Treemoir.app」拖到旁边的 Applications（应用程序）文件夹。
2. 打开「启动台」或「应用程序」，找到「Treemoir」并打开；Dock 与菜单栏会出现年轮图标。
3. Treemoir 只处理你本人这台 Mac 上的数据，只读访问微信目录；不会修改微信数据，也不会替你发消息。

二、第一次打开（未做 Apple 公证，应用为本地 ad-hoc 签名）
如果 macOS 提示“无法打开，因为来自身份不明的开发者”或“无法验证开发者”：
- 在「应用程序」里右键点「Treemoir.app」→ 打开 → 在弹窗里再点“打开”；或
- 打开 系统设置 → 隐私与安全性 → 安全性 → 仍要打开“Treemoir”。
只需要在第一次打开时做这一步。以后重新安装新构建，macOS 可能要求重新确认「完全磁盘访问权限」等权限。

三、权限、主密钥与首次向导
1. 首次启动会显示原生四步欢迎向导：欢迎 → 检查这台 Mac → 整理聊天记录 → 完成（无需浏览器）。
   - 微信数据访问权限：在 系统设置 → 隐私与安全性 → 完全磁盘访问权限 里打开“Treemoir”；
   - 主密钥：读取新消息需要你自己提供微信主密钥（64 位十六进制）。在“终端”运行：
     /Applications/Treemoir.app/Contents/Resources/bin/wechat-index-key-import
     按提示输入（输入不回显），密钥只写入系统钥匙串 com.treemoir.keys；没有密钥也可以先使用已有索引。
   - 以后可从菜单栏年轮图标 →「重新打开欢迎向导…」，或 状态与设置 → 日志与关于 → 重新打开欢迎向导。
2. 检查发现缺权限或没检测到微信时，整理页会停下并提示先处理；处理好后点“重新检查”。
3. 应用不包含钥匙串提取/绕过代码；不读取、不打印、不上传你的密钥或聊天正文。

四、数据目录、旧数据兼容与隐私
- 新用户数据目录：~/Library/Application Support/Treemoir/（索引、向量、缩略图/OCR、人物库、推送记录、日志、运行时令牌 runtime.json 权限 0600）。
- 旧数据兼容：如果本机已有 ~/Library/Application Support/WeChatIndex/ 且新目录尚无状态，Treemoir 只读兼容使用旧目录并提示；不自动移动、不删除旧数据。迁移前请先备份；正常卸载不会删除任何目录。
- 钥匙串：微信主密钥在 com.treemoir.keys；LLM API Key / Bark 设备码在 com.treemoir.push。
- 索引与搜索都在本机完成；只有你主动开启消息推送或人物印象时，相关摘录才会发送给你自己配置的 AI 服务；手机通知经你填写的 Bark 服务器发送。没有遥测。
- 只读：不修改微信原始数据；不代发消息；refresh 助手只解密快照到应用私有镜像目录，不含密钥提取代码。

五、卸载
1. 退出 Treemoir，把 /Applications/Treemoir.app 拖到废纸篓。
2. 可选：删除 ~/Library/Application Support/Treemoir/（包含本机索引、镜像、人物库、推送记录与日志，删后不可恢复；请先备份）。
3. 可选：在「钥匙串访问」里搜索 com.treemoir. 相关条目并删除；旧版条目由你决定是否保留。应用不会自动删除任何数据或钥匙串条目。

六、版本与已知限制
- 版本：${VERSION} (build ${BUILD})；ad-hoc 本地签名，未公证、未上架 App Store；无自动更新。
- 安装包体积未达 ≤300 MB 目标（内置 Python/Node 运行时与本机模型）；共享语义搜索活跃内存约 1.1 GB（闲置约 10 分钟回落）；新消息同步周期约 30 秒。
- PDF 正文抽取使用 pypdf，复杂排版/扫描件可能不完整；语音暂无转写。
- 无关系网、圈子、散点/聚类图（V6 明确不做）；旧 2.x 网页界面已移除。
- 完整说明见安装盘内的 USER_GUIDE.md、RELEASE_NOTES.md、CHANGELOG.md、LICENSE、THIRD_PARTY_NOTICES.md。
EOF

echo "[dmg] create $DMG"
rm -f "$DMG" "$SHA"
hdiutil create -volname "Treemoir ${VERSION}" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
hdiutil verify "$DMG" >/dev/null

echo "[dmg] verify mounted contents"
MOUNT_POINT=$(mktemp -d "${TMPDIR:-/private/tmp}/treemoir-mnt.XXXXXX")
hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT_POINT" "$DMG" >/dev/null
[ -d "$MOUNT_POINT/Treemoir.app/Contents/MacOS" ]
[ -L "$MOUNT_POINT/Applications" ]
[ "$(readlink "$MOUNT_POINT/Applications")" = "/Applications" ]
[ -f "$MOUNT_POINT/安装与使用说明.txt" ]
[ -f "$MOUNT_POINT/USER_GUIDE.md" ]
[ -f "$MOUNT_POINT/RELEASE_NOTES.md" ]
[ -f "$MOUNT_POINT/CHANGELOG.md" ]
[ -f "$MOUNT_POINT/LICENSE" ]
[ -f "$MOUNT_POINT/THIRD_PARTY_NOTICES.md" ]
[ -f "$MOUNT_POINT/Treemoir.app/Contents/Info.plist" ]
[ -f "$MOUNT_POINT/Treemoir.app/Contents/Resources/favicon.svg" ]
grep -q "<title[^>]*>Treemoir" "$MOUNT_POINT/Treemoir.app/Contents/Resources/favicon.svg"
! grep -q "Treemoir" "$MOUNT_POINT/Treemoir.app/Contents/Resources/favicon.svg"
codesign --verify --deep --strict "$MOUNT_POINT/Treemoir.app"
MOUNTED_VERSION=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$MOUNT_POINT/Treemoir.app/Contents/Info.plist")
MOUNTED_BUILD=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleVersion' "$MOUNT_POINT/Treemoir.app/Contents/Info.plist")
MOUNTED_BUNDLE=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$MOUNT_POINT/Treemoir.app/Contents/Info.plist")
if [ "$MOUNTED_VERSION" != "$VERSION" ] || [ "$MOUNTED_BUILD" != "$BUILD" ] || [ "$MOUNTED_BUNDLE" != "com.treemoir.app" ]; then
  echo "mounted app mismatch: ${MOUNTED_VERSION} (${MOUNTED_BUILD}) ${MOUNTED_BUNDLE}" >&2
  exit 1
fi
hdiutil detach "$MOUNT_POINT" -quiet
MOUNT_POINT=""

(cd "$DIST" && shasum -a 256 "$(basename "$DMG")") > "$SHA"
(cd "$DIST" && shasum -a 256 -c "$(basename "$SHA")")
SIZE=$(du -h "$DMG" | awk '{print $1}')
BYTES=$(stat -f%z "$DMG" 2>/dev/null || stat -c%s "$DMG")
echo "[dmg] done: $DMG"
echo "[dmg] size: ${SIZE} (${BYTES} bytes)"
echo "[dmg] sha256: $(awk '{print $1}' "$SHA")"
echo "[dmg] sha256 file: $SHA"
