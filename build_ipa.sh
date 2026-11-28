#!/bin/bash
# ============================================================
# IPA资源助手 · 本地一键打包脚本（需在 macOS + Xcode 上运行）
# 用法:
#   chmod +x build_ipa.sh
#   ./build_ipa.sh                       # 默认 development 签名
#   ./build_ipa.sh ad-hoc                # Ad Hoc 分发
#   ./build_ipa.sh app-store             # App Store 分发
#   TEAM_ID=XXXXXXXXXX BUNDLE_ID=com.xxx.app ./build_ipa.sh development
# ============================================================
set -euo pipefail

cd "$(dirname "$0")"

# ---------- 可配置参数（环境变量可覆盖）----------
TEAM_ID="${TEAM_ID:-}"                              # Apple Developer Team ID，如 ABC123DEFG
BUNDLE_ID="${BUNDLE_ID:-com.yourname.iparesource}"  # Bundle ID
APP_NAME="IPAResource"
SCHEME="IPAResource"
PROJECT="IPAResource.xcodeproj"
METHOD="${1:-development}"                          # development | ad-hoc | app-store | enterprise
CONFIGURATION="${CONFIGURATION:-Release}"
OUTPUT_DIR="${OUTPUT_DIR:-./build}"

echo "============================================================"
echo " IPA资源助手 · IPA 打包"
echo "  签名方式: $METHOD"
echo "  Team ID : ${TEAM_ID:-<未设置，用 Xcode 本机登录的账号>}"
echo "  Bundle  : $BUNDLE_ID"
echo "============================================================"

# ---------- 环境检查 ----------
if ! command -v xcodebuild >/dev/null 2>&1; then
  echo "[错误] 未找到 xcodebuild，请在 macOS 并安装 Xcode 后运行。"
  exit 1
fi
if [ ! -d "$PROJECT" ]; then
  echo "[错误] 未找到 $PROJECT，请在本脚本所在目录运行。"
  exit 1
fi
case "$METHOD" in
  development|ad-hoc|app-store|enterprise) ;;
  *) echo "[错误] 未知签名方式: $METHOD (可选 development/ad-hoc/app-store/enterprise)"; exit 1 ;;
esac

# ---------- 生成 ExportOptions.plist ----------
EXPORT_PLIST="$OUTPUT_DIR/ExportOptions_$METHOD.plist"
mkdir -p "$OUTPUT_DIR"
cat > "$EXPORT_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key><string>$METHOD</string>
  <key>compileBitcode</key><false/>
  <key>signingStyle</key><string>automatic</string>
  $( [ -n "$TEAM_ID" ] && echo "<key>teamID</key><string>$TEAM_ID</string>" )
  <key>stripSwiftSymbols</key><true/>
  <key>thinning</key><string>&lt;none&gt;</string>
</dict>
</plist>
EOF

# ---------- 若设置 Team/Bundle，则临时覆盖工程签名设置 ----------
XCB_ARGS=()
[ -n "$TEAM_ID" ]  && XCB_ARGS+=("DEVELOPMENT_TEAM=$TEAM_ID")
XCB_ARGS+=("PRODUCT_BUNDLE_IDENTIFIER=$BUNDLE_ID")

ARCHIVE_PATH="$OUTPUT_DIR/$APP_NAME.xcarchive"
IPA_PATH="$OUTPUT_DIR/$APP_NAME.ipa"
rm -rf "$ARCHIVE_PATH" "$IPA_PATH"

# ---------- 清理旧构建 ----------
echo "[1/3] 清理旧构建..."
xcodebuild clean -project "$PROJECT" -scheme "$SCHEME" -configuration "$CONFIGURATION" -quiet

# ---------- Archive ----------
echo "[2/3] Archive 编译归档..."
xcodebuild archive \
  -project "$PROJECT" \
  -scheme "$SCHEME" \
  -configuration "$CONFIGURATION" \
  -archivePath "$ARCHIVE_PATH" \
  -destination 'generic/platform=iOS' \
  "${XCB_ARGS[@]}" \
  -allowProvisioningUpdates \
  CODE_SIGNING_ALLOWED=YES

# ---------- Export IPA ----------
echo "[3/3] 导出 IPA ($METHOD)..."
xcodebuild -exportArchive \
  -archivePath "$ARCHIVE_PATH" \
  -exportPath "$OUTPUT_DIR" \
  -exportOptionsPlist "$EXPORT_PLIST" \
  -allowProvisioningUpdates

# 导出产物名可能与 APP_NAME.ipa 不同，统一重命名
EXPORTED=$(find "$OUTPUT_DIR" -maxdepth 1 -name "*.ipa" ! -name "$APP_NAME.ipa" | head -1)
if [ -n "$EXPORTED" ]; then
  mv "$EXPORTED" "$IPA_PATH"
fi

if [ -f "$IPA_PATH" ]; then
  echo ""
  echo "✅ 打包成功: $IPA_PATH"
  ls -lh "$IPA_PATH"
  echo ""
  echo "安装方式: AltStore / 巨魔 TrollStore / 爱思助手 / Xcode Devices 侧载"
else
  echo "[错误] 未找到导出的 IPA，请检查签名配置与控制台报错。"
  exit 1
fi
