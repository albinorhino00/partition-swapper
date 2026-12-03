@echo off
rem Joins the two downloaded parts back into partitionswapper-live.iso (burn-usb.bat also does this automatically).
cd /d "%~dp0"
copy /b partitionswapper-live.iso.part1 + partitionswapper-live.iso.part2 partitionswapper-live.iso
echo.
echo Done: partitionswapper-live.iso
pause
