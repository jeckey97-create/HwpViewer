@echo off
chcp 65001 >nul
title filedrop - 보내기
cd /d "%~dp0"

rem ── 반 코드를 바꾸려면 아래 줄만 고치세요. 학생 PC 와 똑같아야 합니다. ──
set CODE=class

set PY=py -3
where py >nul 2>nul || set PY=python

if "%~1"=="" (
  echo.
  echo   보낼 파일이나 폴더를 이 배치 파일 아이콘 위로 끌어다 놓으세요.
  echo.
  pause >nul
  exit /b 1
)

%PY% filedrop.py push %* --code %CODE%

echo.
echo 아무 키나 누르면 창이 닫힙니다.
pause >nul
