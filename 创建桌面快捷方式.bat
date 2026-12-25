@echo off
chcp 65001 >nul
title Create Balloonist Desktop Shortcut
cd /d "%~dp0"
set "BALLOONIST_ROOT=%~dp0"
powershell -NoProfile -Command "try { $root=$env:BALLOONIST_ROOT; $name='Balloonist'+[char]0x6C14+[char]0x6CE1+[char]0x56FE; $ws=New-Object -ComObject WScript.Shell; $d=[Environment]::GetFolderPath('Desktop'); $s=$ws.CreateShortcut((Join-Path $d ($name+'.lnk'))); $s.TargetPath=(Join-Path $root 'Start-Balloonist.bat'); $s.WorkingDirectory=$root; $s.Description='Balloonist drawing ballooning (local offline)'; $ico=Join-Path $root 'balloonist.ico'; if(Test-Path $ico){$s.IconLocation=$ico}; $s.Save(); Write-Host ('Desktop shortcut created: '+$name) } catch { Write-Host ('[ERROR] '+$_.Exception.Message); exit 1 }"
if errorlevel 1 (
    echo [ERROR] Failed to create the shortcut.
    echo You can still start Balloonist by double-clicking Start-Balloonist.bat.
)
echo.
pause
