@echo off
chcp 65001 >nul
title Recup
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (set "PY=py -3") else (set "PY=python")

%PY% --version >nul 2>nul
if errorlevel 1 (
  echo.
  echo  Python n'est pas installe.
  echo  Installe-le avec :  winget install Python.Python.3.12
  echo  puis relance ce fichier.
  echo.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo  Premiere installation, ca prend une minute...
  %PY% -m venv .venv
  if errorlevel 1 ( echo  Impossible de creer l'environnement Python. & pause & exit /b 1 )
)

set "VPY=.venv\Scripts\python.exe"
"%VPY%" -m pip install --disable-pip-version-check -q -r requirements.txt
rem Les reseaux changent souvent leur code : on garde yt-dlp et gallery-dl a jour a chaque lancement
"%VPY%" -m pip install --disable-pip-version-check -q -U yt-dlp gallery-dl

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo  Conseil : installe ffmpeg pour la qualite max ^(winget install Gyan.FFmpeg^)
)

"%VPY%" run.py
pause
