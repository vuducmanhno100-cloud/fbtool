@echo off
REM Chạy dev (có console để xem log)
if not exist .venv (
  python -m venv .venv
  call .venv\Scripts\activate.bat
  pip install -r requirements.txt
  python -m camoufox fetch
) else (
  call .venv\Scripts\activate.bat
)
python main.py