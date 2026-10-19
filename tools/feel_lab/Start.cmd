@echo off
rem mora feel lab: card designs and suggestion logic on the real local model.
set PYTHONPATH=C:\idee\lokal-ki\train\.venv\Lib\site-packages;%~dp0..\..
start "" http://127.0.0.1:8095
"C:\Users\elisc\AppData\Roaming\uv\python\cpython-3.12.13-windows-x86_64-none\python.exe" "%~dp0server.py"
