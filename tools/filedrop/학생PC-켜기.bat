@echo off
chcp 65001 >nul
title filedrop - 받는 컴퓨터 (닫지 마세요)
cd /d "%~dp0"

rem ── 반 코드를 바꾸려면 아래 줄만 고치세요. 선생님 PC 와 똑같아야 합니다. ──
set CODE=class

set PY=py -3
where py >nul 2>nul || set PY=python

%PY% filedrop.py student --code %CODE%

echo.
echo 종료되었습니다. 아무 키나 누르면 창이 닫힙니다.
pause >nul
