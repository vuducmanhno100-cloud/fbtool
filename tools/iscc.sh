#!/usr/bin/env bash
# Tìm ISCC.exe (trình biên dịch Inno Setup 6); chưa có thì cài qua winget rồi chạy với các tham số truyền vào.
set -euo pipefail

find_iscc() {
  command -v iscc 2>/dev/null && return
  command -v ISCC.exe 2>/dev/null && return
  local p
  for p in "/c/Program Files (x86)/Inno Setup 6/ISCC.exe" "/c/Program Files/Inno Setup 6/ISCC.exe" \
           "$(cygpath -u "${LOCALAPPDATA:-C:\\}" 2>/dev/null)/Programs/Inno Setup 6/ISCC.exe"; do
    [ -f "$p" ] && { echo "$p"; return; }
  done
  return 1
}

ISCC="$(find_iscc || true)"
if [ -z "$ISCC" ]; then
  echo "[*] Chưa có Inno Setup 6 -> cài qua winget"
  winget install -e --id JRSoftware.InnoSetup --accept-source-agreements --accept-package-agreements
  ISCC="$(find_iscc || true)"
  [ -n "$ISCC" ] || { echo "[LỖI] Không tìm thấy ISCC.exe sau khi cài. Mở Git Bash mới rồi chạy lại make."; exit 1; }
fi
echo "[OK] ISCC: $ISCC"
# Không cho Git Bash đổi tham số dạng /DAppVersion=... thành đường dẫn
MSYS2_ARG_CONV_EXCL="*" "$ISCC" "$@"
