@echo off
cd /d "%~dp0"
set "GEE_PYTHON="
if exist ".venv\Scripts\python.exe" set "GEE_PYTHON=%CD%\.venv\Scripts\python.exe"
if defined GEE_PYTHON goto launch
if defined CONDA_PREFIX if /i not "%CONDA_DEFAULT_ENV%"=="base" if exist "%CONDA_PREFIX%\python.exe" set "GEE_PYTHON=%CONDA_PREFIX%\python.exe"
if defined GEE_PYTHON goto launch
set "GEE_CONDA_BASE="
for /f "delims=" %%i in ('where conda 2^>nul') do (
    if exist "%%~dpi..\condabin\conda.bat" for %%j in ("%%~dpi..") do set "GEE_CONDA_BASE=%%~fj"
    if not defined GEE_CONDA_BASE if exist "%%~dpi..\..\condabin\conda.bat" for %%j in ("%%~dpi..\..") do set "GEE_CONDA_BASE=%%~fj"
    goto conda_found
)
goto missing
:conda_found
if not defined GEE_CONDA_BASE for /f "delims=" %%i in ('conda info --base') do set "GEE_CONDA_BASE=%%i"
if exist "%GEE_CONDA_BASE%\envs\gee-tool\python.exe" set "GEE_PYTHON=%GEE_CONDA_BASE%\envs\gee-tool\python.exe"
if not defined GEE_PYTHON if exist "%GEE_CONDA_BASE%\envs\geepy12\python.exe" set "GEE_PYTHON=%GEE_CONDA_BASE%\envs\geepy12\python.exe"
if not defined GEE_PYTHON goto missing
:launch
echo Using Python: %GEE_PYTHON%
"%GEE_PYTHON%" start.py %*
if errorlevel 1 goto failed
exit /b 0
:missing
echo Python environment not found. Create gee-tool or .venv, or activate a Conda environment.
:failed
echo Launch failed. See the error above.
pause
exit /b 1
