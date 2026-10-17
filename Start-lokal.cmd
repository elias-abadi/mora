@echo off
rem mora with the local AI (branch lokal-ki). Own profile folder - your normal mora profile is not touched.
rem Quit any other running mora / typing assist first: two keyboard hooks at once would both correct.
set PYTHONPATH=%~dp0
set MORA_DATA_DIR=C:\idee\lokal-ki\mora-daten
"C:\idee\lokal-ki\train\.venv\Scripts\python.exe" -m mora

