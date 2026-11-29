@echo off
chcp 65001 >NUL
cd /d "%~dp0"
title Eczane Veresiye Onay Programi
set PY=python
where py >NUL 2>NUL && set PY=py -3
%PY% app.py
echo.
echo Program kapandi. Bir hata varsa yukaridaki yaziyi okuyun.
pause
