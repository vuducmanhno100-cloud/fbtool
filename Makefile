# Build FB Comment Tool trong Git Bash (cần GNU make: winget install ezwinports.make)
#   make            = make installer : bộ cài dist/installer/FBCommentTool-Setup.exe (+ .sha256)
#   make dev        : chạy bản dev (tự nâng thư viện + Camoufox lên bản mới nhất)
#   make exe        : chỉ build thư mục app dist/FBCommentTool/
#   make selftest   : kiểm tra bản build mở được Camoufox
#   make release    : build + tạo GitHub Release v<version> (cần gh CLI) để các máy tự cập nhật
#   make clean      : xóa build/ dist/      make distclean : xóa cả .venv/
SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := installer
# Python in tiếng Việt qua pipe của make (mặc định Windows dùng cp1252 → UnicodeEncodeError)
export PYTHONUTF8 := 1
export PYTHONIOENCODING := utf-8

APP     := FBCommentTool
PY      ?= python
ifeq ($(OS),Windows_NT)
  VPY := .venv/Scripts/python.exe
else
  VPY := .venv/bin/python
endif
VERSION := $(shell sed -n 's/^__version__ = "\(.*\)"/\1/p' fbtool/__init__.py)
DIST    := dist/$(APP)
SETUP   := dist/installer/$(APP)-Setup.exe
SOURCES := $(shell find fbtool -name '*.py') main.py fbtool.spec requirements.txt
DATA_DIR := $$( [ -n "$${APPDATA:-}" ] && echo "$$(cygpath -u "$$APPDATA")/$(APP)" || echo "$$HOME/.$(APP)" )

.PHONY: installer env dev exe selftest release clean distclean version

version:
	@echo $(VERSION)

env:
	$(PY) tools/check_env.py min

dev:
	$(PY) tools/check_env.py latest
	$(VPY) main.py

assets/app.ico:  # chỉ tạo khi chưa có — đè file này bằng icon riêng nếu muốn
	$(VPY) tools/make_icon.py $@

build/seed.db: fbtool/core/db.py
	@mkdir -p build
	$(VPY) -c "from fbtool.core import db; db.build_seed('build/seed.db')"

$(DIST)/$(APP).exe: $(SOURCES) build/seed.db assets/app.ico
	@# app chạy từ dist/ khóa file bên trong → PyInstaller không xóa được thư mục cũ
	@if [ "$(OS)" = "Windows_NT" ] && powershell -NoProfile -Command "if (Get-Process $(APP) -ErrorAction SilentlyContinue | ? { \$$_.Path -like '*\dist\$(APP)\*' }) { exit 0 } else { exit 1 }"; then \
		echo "[LỖI] $(APP).exe trong dist/ đang chạy — thoát app (chuột phải icon khay → Thoát) rồi chạy lại make"; exit 1; fi
	$(VPY) -m PyInstaller --noconfirm --clean fbtool.spec
	@touch "$@"

exe: env $(DIST)/$(APP).exe

selftest: exe
	@log="$(DATA_DIR)/logs/selftest.txt"; rm -f "$$log"; \
	echo "===== Selftest $(DIST)/$(APP).exe ====="; \
	rc=0; "$(DIST)/$(APP).exe" --selftest || rc=$$?; cat "$$log" 2>/dev/null || true; exit $$rc

$(SETUP): $(DIST)/$(APP).exe installer/fbtool.iss
	bash tools/iscc.sh /Q /DAppVersion=$(VERSION) installer/fbtool.iss
	cd dist/installer && sha256sum $(APP)-Setup.exe > $(APP)-Setup.exe.sha256
	@echo; echo "Xong: $(SETUP) ($(VERSION)) — $$(du -h $(SETUP) | cut -f1)"

installer: selftest $(SETUP)

release: installer
	@git diff --quiet || { echo "[LỖI] còn thay đổi chưa commit"; exit 1; }
	@! git rev-parse -q --verify "refs/tags/v$(VERSION)" >/dev/null || { echo "[LỖI] tag v$(VERSION) đã có — tăng __version__ trong fbtool/__init__.py"; exit 1; }
	gh release create v$(VERSION) $(SETUP) $(SETUP).sha256 --title "v$(VERSION)" --notes "FB Comment Tool $(VERSION)"

clean:
	rm -rf build dist

distclean: clean
	rm -rf .venv
