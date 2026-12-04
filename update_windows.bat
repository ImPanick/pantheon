@echo off
setlocal
title Update Pantheon Docker Deployment

pushd "%~dp0" >nul

echo =========================================
echo Updating Pantheon Docker deployment
echo =========================================
echo.

where git >nul 2>nul
if errorlevel 1 (
  echo [!] Git was not found on PATH.
  echo     Install Git for Windows, then run this script again.
  goto :fail
)

where docker >nul 2>nul
if errorlevel 1 (
  echo [!] Docker was not found on PATH.
  echo     Start Docker Desktop, then run this script again.
  goto :fail
)

docker compose version >nul 2>nul
if errorlevel 1 (
  echo [!] Docker Compose is not available.
  echo     Update Docker Desktop, then run this script again.
  goto :fail
)

rem B2360: a release install is a checkout of a version tag, not a branch,
rem so it updates by moving to the newest release tag and pulling that
rem release's images. A branch checkout keeps the pull-and-build below.
git symbolic-ref -q HEAD >nul 2>nul
if errorlevel 1 goto :release

echo [+] Pulling latest code...
git pull --ff-only
if errorlevel 1 goto :fail

echo.
echo [+] Rebuilding and restarting containers...
docker compose up -d --build
if errorlevel 1 goto :fail

echo.
echo [+] Removing dangling Docker images...
docker image prune -f
if errorlevel 1 goto :fail

echo.
echo =========================================
echo Update completed successfully.
echo =========================================
goto :done

:release
echo [+] Fetching releases...
git fetch --tags --quiet
if errorlevel 1 goto :fail
set "NEWEST="
rem Newest first; a tag with a dash (v0.4.0-rc.1) is a pre-release and skipped.
for /f "delims=" %%t in ('git tag -l "v*" --sort^=-v:refname') do (
  if not defined NEWEST (
    echo %%t| findstr /c:"-" >nul || set "NEWEST=%%t"
  )
)
if not defined NEWEST (
  echo [!] No release tag was found.
  goto :fail
)
echo [+] Moving to release %NEWEST%...
git checkout --quiet %NEWEST%
if errorlevel 1 goto :fail

echo.
echo [+] Pulling the release's images...
rem A service a release does not publish (phone tools on, a VM on arm64) is
rem built by `up` below; `up` still stops if the app image cannot be fetched.
docker compose pull --ignore-pull-failures
if errorlevel 1 goto :fail

echo.
echo [+] Restarting containers...
docker compose up -d
if errorlevel 1 goto :fail

echo.
echo [+] Removing dangling Docker images...
docker image prune -f
if errorlevel 1 goto :fail

echo.
echo =========================================
echo Updated to %NEWEST%.
echo =========================================
goto :done

:fail
echo.
echo Update failed. Check the message above and try again.

:done
popd >nul
pause
