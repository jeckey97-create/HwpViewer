@echo off
chcp 65001 >nul
title filedrop - 수업 화면 (닫지 마세요)
cd /d "%~dp0"

rem ── 학생 화면 위에 뜰 제목. 바꾸고 싶으면 이 줄만 고치세요. ──
set TITLE=수업 자료

set PY=py -3
where py >nul 2>nul || set PY=python

%PY% filedrop.py class --title "%TITLE%" %*

echo.
echo 수업 화면을 닫았습니다. 아무 키나 누르면 창이 닫힙니다.
pause >nul
