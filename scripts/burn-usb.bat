@echo off
rem Double-click to write partitionswapper-live.iso to a USB stick (asks for admin rights).
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"%~dp0burn-usb.ps1\"'"
