@echo off
REM Build dist\FBCommentTool.exe (+ file .sha256 de dang len GitHub Release cho auto update)
setlocal EnableExtensions

REM ---------- Yeu cau quyen Administrator ----------
fltmc >nul 2>&1
if errorlevel 1 (
    echo [*] Can quyen Administrator, dang yeu cau UAC...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
        "Start-Process -FilePath '%~f0' -WorkingDirectory '%~dp0' -Verb RunAs"
    if errorlevel 1 (
        echo [LOI] Khong duoc cap quyen Administrator. Dung lai.
        pause
        exit /b 1
    )
    exit /b 0
)
REM Cua so admin mac dinh mo o System32 -> quay ve thu muc du an
cd /d "%~dp0"
echo [OK] Dang chay voi quyen Administrator tai: %CD%
set "VENV_PY=.venv\Scripts\python.exe"

call tools\check_env.bat min || goto :err

echo.
echo ===== Tao seed DB nhung vao EXE =====
"%VENV_PY%" -c "import database; database.build_seed(r'build\seed.db')" || goto :err

echo.
echo ===== Build EXE =====
"%VENV_PY%" -m PyInstaller --noconfirm --clean build.spec || goto :err
"%VENV_PY%" -c "import hashlib; h=hashlib.sha256(open(r'dist\FBCommentTool.exe','rb').read()).hexdigest(); open(r'dist\FBCommentTool.exe.sha256','w').write(h+'  FBCommentTool.exe\n'); print('SHA-256:', h)" || goto :err

echo.
echo ===== Selftest EXE =====
del "%APPDATA%\FBCommentTool\logs\selftest.txt" >nul 2>&1
start "" /wait dist\FBCommentTool.exe --selftest
set RC=%ERRORLEVEL%
type "%APPDATA%\FBCommentTool\logs\selftest.txt"
if not "%RC%"=="0" goto :err

echo.
echo Xong: dist\FBCommentTool.exe + dist\FBCommentTool.exe.sha256
echo Muon may khac tu cap nhat: tang APP_VERSION trong version.py truoc khi build,
echo roi tao GitHub Release tag vX.Y.Z va dinh kem ca 2 file tren.
pause
exit /b 0

:err
echo.
echo Build loi.
pause
exit /b 1
