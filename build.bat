@echo off
REM Build FBCommentTool.exe (chay trong thu muc du an)
setlocal
python -m venv .venv || goto :err
call .venv\Scripts\activate.bat
pip install -r requirements.txt || goto :err
REM Tai binary Camoufox vao cache de build.spec bundle vao EXE
python -m camoufox fetch || goto :err
pyinstaller --noconfirm --clean build.spec || goto :err

echo.
echo Kiem tra EXE mo duoc Camoufox bundle (selftest)...
start "" /wait dist\FBCommentTool.exe --selftest
set RC=%ERRORLEVEL%
type "%APPDATA%\FBCommentTool\logs\selftest.txt"
if not "%RC%"=="0" goto :err
echo.
echo Xong: dist\FBCommentTool.exe
goto :eof
:err
echo Build loi.
exit /b 1