@echo off
chcp 65001 >NUL
cd /d "%~dp0"
title Veresiye Onay - EXE hazirlaniyor
set PY=python
where py >NUL 2>NUL && set PY=py -3

echo ============================================================
echo  Veresiye Onay programi EXE dosyasina cevriliyor.
echo  Internet baglantisi gerekir. 2-5 dakika surebilir.
echo ============================================================
echo.
echo [1/3] Gerekli parcalar indiriliyor...
%PY% -m pip install --upgrade pyinstaller
if errorlevel 1 goto hata
REM pywebview: programin kendi penceresi. Kurulamazsa program Edge penceresinde acilir.
%PY% -m pip install --upgrade pywebview
if errorlevel 1 echo  (Uyari: pywebview kurulamadi, program Edge penceresiyle acilacak.)

echo.
echo [2/3] EXE olusturuluyor...
%PY% -m PyInstaller --noconfirm --clean --onefile --windowed --name VeresiyeOnay --add-data "arayuz;arayuz" --add-data "surum.txt;." app.py
if errorlevel 1 goto hata
copy /Y "dist\VeresiyeOnay.exe" "VeresiyeOnay.exe" >NUL
if errorlevel 1 goto hata
rmdir /S /Q build 2>NUL
rmdir /S /Q dist 2>NUL
del /Q VeresiyeOnay.spec 2>NUL

echo.
echo [3/3] Masaustune kisayol koyuluyor...
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Veresiye Onay.lnk'); $s.TargetPath='%~dp0VeresiyeOnay.exe'; $s.WorkingDirectory='%~dp0'; $s.Save()"

echo.
echo ============================================================
echo  TAMAM. Masaustundeki "Veresiye Onay" simgesine cift tiklayin.
echo  VeresiyeOnay.exe bu klasorde. Kayitlar da bu klasorde kalir,
echo  bu yuzden exe dosyasini baska yere TASIMAYIN, kisayolu kullanin.
echo ============================================================
pause
exit /b 0

:hata
echo.
echo Bir hata oldu. Yukaridaki yazinin ekran goruntusunu gonderin.
pause
exit /b 1
