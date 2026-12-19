#!/bin/bash
# 构建 arm64 deb —— 在 CardputerZero 上执行：bash packaging/build_deb.sh
set -euo pipefail
# ADB 可能带入不存在的 /data/local/tmp，导致 dpkg-deb 无法创建 control 临时文件。
if [[ -n "${TMPDIR:-}" && ! -d "$TMPDIR" ]]; then
    export TMPDIR=/tmp
fi
cd "$(dirname "$0")/.."

PKG=cp0-ir-master
VERSION=${VERSION:-1.0.1+i18n6}
ARCH=${ARCH:-arm64}
# 不清空 build，保留旧包、源码归档和演示视频。
mkdir -p build
WORK=$(mktemp -d "build/.${PKG}.XXXXXX")
trap 'rm -rf -- "$WORK"' EXIT
STAGE="$WORK/root"
export COPYFILE_DISABLE=1
mkdir -p "$STAGE/DEBIAN" \
         "$STAGE/usr/bin" \
         "$STAGE/usr/lib/${PKG}" \
         "$STAGE/usr/share/APPLaunch/applications" \
         "$STAGE/usr/share/APPLaunch/share/images" \
         "$STAGE/usr/share/doc/${PKG}"

install -m 644 src/miir.py             "$STAGE/usr/lib/${PKG}/miir.py"
install -m 644 src/kkac.py             "$STAGE/usr/lib/${PKG}/kkac.py"
install -m 644 src/cp0_pinyin.py       "$STAGE/usr/lib/${PKG}/cp0_pinyin.py"
install -m 644 src/irlearn.py          "$STAGE/usr/lib/${PKG}/irlearn.py"
install -m 644 src/flipper_db.py       "$STAGE/usr/lib/${PKG}/flipper_db.py"
install -m 644 src/flipper_ir.py       "$STAGE/usr/lib/${PKG}/flipper_ir.py"
install -m 644 src/i18n.py             "$STAGE/usr/lib/${PKG}/i18n.py"
install -m 644 src/i18n_en.py          "$STAGE/usr/lib/${PKG}/i18n_en.py"
install -m 644 src/cp0_brands_en.py    "$STAGE/usr/lib/${PKG}/cp0_brands_en.py"
install -m 644 src/cp0_ir_remote.py    "$STAGE/usr/lib/${PKG}/cp0_ir_remote.py"
install -m 644 assets/cp0-ir-master.png "$STAGE/usr/share/APPLaunch/share/images/cp0-ir-master.png"
install -m 644 packaging/cp0-ir-master.desktop \
    "$STAGE/usr/share/APPLaunch/applications/cp0-ir-master.desktop"
install -m 644 packaging/copyright     "$STAGE/usr/share/doc/${PKG}/copyright"
install -m 644 NOTICE                  "$STAGE/usr/share/doc/${PKG}/NOTICE"

cat > "$STAGE/usr/bin/${PKG}" <<'LAUNCH'
#!/bin/sh
# APPLaunch 入口：原生 framebuffer 应用，无浏览器、无 HTTP 服务
exec /usr/bin/python3 /usr/lib/cp0-ir-master/cp0_ir_remote.py "$@"
LAUNCH
chmod 755 "$STAGE/usr/bin/${PKG}"

find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f -name "*.py" -exec chmod 644 {} +

SIZE=$(du -sk "$STAGE/usr" | cut -f1)
sed -e "s/@PKG@/${PKG}/" -e "s/@VERSION@/${VERSION}/" \
    -e "s/@ARCH@/${ARCH}/" -e "s/@SIZE@/${SIZE}/" \
    packaging/control.in > "$STAGE/DEBIAN/control"
chmod 644 "$STAGE/DEBIAN/control"

OUT="build/${PKG}_${VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group -Zgzip -z9 "$STAGE" "$WORK/package.deb" >/dev/null
mv -f "$WORK/package.deb" "$OUT"
echo "built: $OUT  ($(du -h "$OUT" | cut -f1))"
echo "--- control ---"
dpkg-deb -f "$OUT" Package Version Architecture Depends
echo "--- files ---"
dpkg-deb -c "$OUT" | awk '{print $1, $6}'
