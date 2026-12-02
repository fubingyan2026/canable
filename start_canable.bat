@echo off
setlocal
pushd "%~dp0" || goto directory_error

set "CANABLE_PYTHON=.venv\Scripts\python.exe"
set "CANABLE_PYTHON_ARGS="
if exist "%CANABLE_PYTHON%" (
    "%CANABLE_PYTHON%" -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
    if not errorlevel 1 goto launch
)

set "CANABLE_PYTHON=python"
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto launch

set "CANABLE_PYTHON=py"
set "CANABLE_PYTHON_ARGS=-3"
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto launch

echo ERROR: Install Python 3.10 or newer ^(3.12 recommended^) and add it to PATH.
set "CANABLE_EXIT=1"
goto failed

:launch
"%CANABLE_PYTHON%" %CANABLE_PYTHON_ARGS% -B cangui.py
set "CANABLE_EXIT=%ERRORLEVEL%"
if "%CANABLE_EXIT%"=="0" goto done
echo.
echo CANable exited with code %CANABLE_EXIT%.
echo If dependencies are missing, run:
echo   "%CANABLE_PYTHON%" %CANABLE_PYTHON_ARGS% -m pip install -r requirements.txt

:failed
pause

:done
popd
exit /b %CANABLE_EXIT%

:directory_error
echo ERROR: Cannot open the CANable project folder.
pause
exit /b 1
