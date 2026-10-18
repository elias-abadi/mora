@echo off
rem mora with the local AI (branch lokal-ki). Own profile folder - your normal mora profile is not touched.
rem Quit any other running mora / typing assist first: two keyboard hooks at once would both correct.
rem Smart App Control blocks the venv launcher since 2026-10-18: the uv interpreter runs with the venv's packages.
set PYTHONPATH=%~dp0;C:\idee\lokal-ki\train\.venv\Lib\site-packages
set MORA_DATA_DIR=C:\idee\lokal-ki\mora-daten
"C:\Users\elisc\AppData\Roaming\uv\python\cpython-3.12.13-windows-x86_64-none\python.exe" -m mora
