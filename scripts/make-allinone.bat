@echo off
rem Builds PartitionSwapper-AllInOne.exe = USB Creator + built-in ISO (one file, no download needed).
rem Put this file, PartitionSwapper-USB-Creator.exe, partitionswapper-live.iso and allinone-trailer.bin in one folder.
cd /d "%~dp0"
for %%F in (PartitionSwapper-USB-Creator.exe partitionswapper-live.iso allinone-trailer.bin) do if not exist "%%F" (echo Missing %%F & pause & exit /b 1)
echo Building PartitionSwapper-AllInOne.exe, please wait...
copy /b PartitionSwapper-USB-Creator.exe + partitionswapper-live.iso + allinone-trailer.bin PartitionSwapper-AllInOne.exe >nul
for %%A in (PartitionSwapper-AllInOne.exe) do echo Done: PartitionSwapper-AllInOne.exe (%%~zA bytes, should be 604126256)
pause
