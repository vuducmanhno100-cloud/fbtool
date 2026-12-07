@echo off
REM Chay ban dev (co console xem log). Moi lan chay deu kiem tra va nang thu vien + Camoufox len ban moi nhat.
setlocal
cd /d "%~dp0"
call tools\check_env.bat latest || (pause & exit /b 1)
.venv\Scripts\python.exe main.py
