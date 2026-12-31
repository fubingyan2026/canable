@echo off
setlocal
pushd "%~dp0" || goto directory_error

set "NANO_PYTHON=.venv\Scripts\python.exe"
set "NANO_PYTHON_ARGS="
if exist "%NANO_PYTHON%" (
    "%NANO_PYTHON%" -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
    if not errorlevel 1 goto launch
)

set "NANO_PYTHON=python"
python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto launch

set "NANO_PYTHON=py"
set "NANO_PYTHON_ARGS=-3"
py -3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto launch

echo ERROR: Install Python 3.9 or newer ^(3.12 recommended^) and add it to PATH.
set "NANO_EXIT=1"
goto failed

:launch
"%NANO_PYTHON%" %NANO_PYTHON_ARGS% -B -m nano
set "NANO_EXIT=%ERRORLEVEL%"
if "%NANO_EXIT%"=="0" goto done
echo.
echo Nano exited with code %NANO_EXIT%.
echo If PySide6 is missing, run:
echo   "%NANO_PYTHON%" %NANO_PYTHON_ARGS% -m pip install PySide6

:failed
pause

:done
popd
exit /b %NANO_EXIT%

:directory_error
echo ERROR: Cannot open the Nano project folder.
pause
exit /b 1
