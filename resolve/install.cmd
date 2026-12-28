@echo off
rem Registers the AutoCaption panel with DaVinci Resolve Studio by linking this
rem folder into Resolve's Workflow Integration Plugins folder. Run it once, then
rem restart Resolve: the panel is under Workspace ^> Workflow Integrations.
rem Edits to the repo are live after that, the same way the Premiere junction is.
setlocal
set "HERE=%~dp0"
set "HERE=%HERE:~0,-1%"
set "PLUGINS=%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Workflow Integration Plugins"
set "LINK=%PLUGINS%\com.phakeo.autocaption"

if not exist "%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting" (
  echo DaVinci Resolve was not found under %PROGRAMDATA%.
  echo Is yours a portable build? Then open it, and run this again while it is open.
  pause
  exit /b 1
)
if not exist "%PLUGINS%" mkdir "%PLUGINS%"
if exist "%LINK%" (
  echo Already installed: "%LINK%"
  pause
  exit /b 0
)
mklink /J "%LINK%" "%HERE%"
if errorlevel 1 (
  pause
  exit /b 1
)
echo Installed. Restart Resolve, then open Workspace ^> Workflow Integrations ^> AutoCaption.
pause
