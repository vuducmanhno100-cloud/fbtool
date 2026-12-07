@echo off
REM Kiem tra / cai / update moi truong: Python, venv, pip, requirements.txt, Camoufox browser.
REM   check_env.bat min     : chi cai/update khi thieu hoac thap hon yeu cau (build.bat)
REM   check_env.bat latest  : them buoc nang moi goi len ban moi nhat cho phep (run_dev.bat)
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0.."
set "MODE=%~1"
if "%MODE%"=="" set "MODE=min"

REM ---------- Cau hinh ----------
set "PY_MIN_MAJOR=3"
set "PY_MIN_MINOR=11"
set "PY_WINGET_ID=Python.Python.3.12"
set "PY_INSTALL_DIR=%ProgramFiles%\Python312"
set "PIP_MIN=24.0"
set "REQ_FILE=requirements.txt"
set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

if not exist "%REQ_FILE%" (
    echo [LOI] Khong tim thay %REQ_FILE%
    goto :err
)

REM ---------- 1. Kiem tra Python he thong ----------
echo.
echo ===== [1/5] Kiem tra Python ^(yeu cau ^>= %PY_MIN_MAJOR%.%PY_MIN_MINOR%^) =====
set "PY_EXE=python"
call :check_python
if errorlevel 1 (
    call :install_python || goto :err
    call :check_python
    if errorlevel 1 (
        echo [LOI] Van khong tim thay Python ^>= %PY_MIN_MAJOR%.%PY_MIN_MINOR% sau khi cai.
        echo     Hay dong cua so nay, mo lai va chay build.bat lan nua.
        goto :err
    )
)

REM ---------- 2. Kiem tra virtualenv ----------
echo.
echo ===== [2/5] Kiem tra virtualenv %VENV_DIR% =====
set "VENV_OK=0"
if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys; sys.exit(0 if sys.version_info >= (%PY_MIN_MAJOR%, %PY_MIN_MINOR%) else 1)" >nul 2>&1
    if not errorlevel 1 set "VENV_OK=1"
)
if "!VENV_OK!"=="1" (
    for /f "delims=" %%V in ('%VENV_PY% --version 2^>^&1') do echo [OK] venv da co: %%V
) else (
    if exist "%VENV_DIR%" (
        echo [*] venv hong hoac Python trong venv qua cu -^> tao lai
        rmdir /s /q "%VENV_DIR%"
    ) else (
        echo [*] Chua co venv -^> tao moi
    )
    "%PY_EXE%" -m venv "%VENV_DIR%" || goto :err
)

REM ---------- 3. Kiem tra pip ----------
echo.
echo ===== [3/5] Kiem tra pip ^(yeu cau ^>= %PIP_MIN%^) =====
"%VENV_PY%" -m pip --version >nul 2>&1
if errorlevel 1 (
    echo [*] venv chua co pip -^> ensurepip
    "%VENV_PY%" -m ensurepip --upgrade || goto :err
)
call :pkg_ok pip %PIP_MIN%
if errorlevel 1 (
    "%VENV_PY%" -m pip install --upgrade "pip>=%PIP_MIN%" || goto :err
)

REM ---------- 4. Kiem tra cac goi trong requirements.txt ----------
echo.
echo ===== [4/5] Kiem tra goi trong %REQ_FILE% =====
set "NEED_INSTALL=0"
for /f "usebackq eol=# tokens=1,2 delims=<>=~;, " %%A in ("%REQ_FILE%") do (
    call :pkg_ok %%A %%B
    if errorlevel 1 set "NEED_INSTALL=1"
)
REM Cai qua -r de pip ton trong ca gioi han tren (vd camoufox<0.6); goi da dat thi pip giu nguyen
if "!NEED_INSTALL!"=="1" (
    echo [*] Cai / update cac goi thieu hoac thap hon yeu cau...
    "%VENV_PY%" -m pip install -r "%REQ_FILE%" || goto :err
)
if /i "%MODE%"=="latest" (
    echo [*] Che do latest: nang tat ca goi len ban moi nhat cho phep trong %REQ_FILE%
    "%VENV_PY%" -m pip install --upgrade --upgrade-strategy eager -r "%REQ_FILE%" || goto :err
)

REM ---------- 5. Kiem tra Camoufox browser ----------
echo.
echo ===== [5/5] Kiem tra Camoufox browser =====
"%VENV_PY%" -c "from camoufox.pkgman import camoufox_path; print('     ', camoufox_path(download_if_missing=False))" 2>nul
if errorlevel 1 (
    echo [*] Camoufox browser chua co hoac khong khop version goi camoufox -^> fetch
    "%VENV_PY%" -m camoufox fetch || goto :err
) else (
    echo [OK] Camoufox browser da co va dung version
)

echo.
echo [OK] Moi truong san sang ^(%MODE%^)
exit /b 0

:err
echo.
echo [LOI] Kiem tra moi truong that bai.
exit /b 1


REM ============================================================
REM  :check_python  -> errorlevel 0 neu %PY_EXE% chay duoc va du version
REM ============================================================
:check_python
"%PY_EXE%" -c "import sys" >nul 2>&1
if errorlevel 1 (
    echo [LOI] Khong tim thay Python ^(%PY_EXE%^)
    exit /b 1
)
set "PY_VER="
"%PY_EXE%" -c "import sys; print(sys.version.split()[0])" > "%TEMP%\fbtool_pyver.txt" 2>nul
set /p PY_VER=<"%TEMP%\fbtool_pyver.txt"
del "%TEMP%\fbtool_pyver.txt" >nul 2>&1
"%PY_EXE%" -c "import sys; sys.exit(0 if sys.version_info >= (%PY_MIN_MAJOR%, %PY_MIN_MINOR%) else 1)"
if errorlevel 1 (
    echo [LOI] Python !PY_VER! thap hon yeu cau %PY_MIN_MAJOR%.%PY_MIN_MINOR%
    exit /b 1
)
echo [OK] Python !PY_VER!
exit /b 0


REM ============================================================
REM  :install_python  -> cai / update Python qua winget (machine scope)
REM ============================================================
:install_python
where winget >nul 2>&1
if errorlevel 1 (
    echo [LOI] May khong co winget. Hay cai Python ^>= %PY_MIN_MAJOR%.%PY_MIN_MINOR% thu cong
    echo     tu https://www.python.org/downloads/ ^(tick "Add python.exe to PATH"^)
    exit /b 1
)
echo [*] Dang cai / update %PY_WINGET_ID% bang winget...
winget install -e --id %PY_WINGET_ID% --scope machine --silent --accept-source-agreements --accept-package-agreements
REM winget tra ma loi khac 0 khi "da cai ban moi nhat" -> khong dung errorlevel o day,
REM kiem tra lai bang :check_python ben tren.

REM Nap lai PATH tu registry (cua so hien tai chua thay PATH moi)
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')"`) do set "PATH=%%P"

REM Uu tien dung dung ban vua cai (tranh ban Python cu dung truoc trong PATH)
if exist "%PY_INSTALL_DIR%\python.exe" (
    set "PY_EXE=%PY_INSTALL_DIR%\python.exe"
) else (
    set "PY_EXE=python"
)
exit /b 0


REM ============================================================
REM  :pkg_ok <ten_goi> [version_toi_thieu]
REM  Doc version da cai bang "pip show" va so sanh voi yeu cau.
REM  errorlevel 0 = dat, 1 = chua cai hoac thap hon
REM ============================================================
:pkg_ok
set "PKG=%~1"
set "REQ=%~2"
set "CUR="
REM VENV_PY la duong dan tuong doi khong dau cach -> khong boc nhay trong for /f
for /f "tokens=1,* delims=: " %%a in ('%VENV_PY% -m pip show %PKG% 2^>nul ^| findstr /b /c:Version:') do set "CUR=%%b"
if not defined CUR (
    echo [*] %PKG%: chua cai
    exit /b 1
)
if not defined REQ (
    echo [OK] %PKG% %CUR%
    exit /b 0
)
"%VENV_PY%" -c "import sys; from pip._vendor.packaging.version import Version as V; sys.exit(0 if V(sys.argv[1]) >= V(sys.argv[2]) else 1)" %CUR% %REQ% >nul 2>&1
if errorlevel 1 (
    echo [*] %PKG%: %CUR% ^< %REQ%
    exit /b 1
)
echo [OK] %PKG% %CUR% ^(^>= %REQ%^)
exit /b 0
