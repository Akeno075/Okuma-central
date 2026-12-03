@echo off
setlocal

set "ROOT=%~dp0"
set "CSC=%WINDIR%\Microsoft.NET\Framework\v4.0.30319\csc.exe"
set "THINC_DLL=D:\Program Files\Okuma\THINC API\ThincLathe\lib\Okuma.CLDATAPI.dll"
set "OUT=%ROOT%ThincBridge_V3_2.exe"
set "TEMP_OUT=%TEMP%\ThincBridge_V3_2_build.exe"
set "SOURCE=%ROOT%ThincBridge_V3_2.cs"

if not exist "%CSC%" (
    echo ERROR: No se encontro el compilador .NET Framework:
    echo %CSC%
    exit /b 1
)

if not exist "%SOURCE%" (
    echo ERROR: No se encontro el codigo fuente:
    echo %SOURCE%
    exit /b 1
)

if not exist "%THINC_DLL%" (
    set "THINC_DLL=C:\Windows\Microsoft.NET\assembly\GAC_32\Okuma.CLDATAPI\v4.0_3.3.1.0__b1995dacb00ab534\Okuma.CLDATAPI.dll"
)

if not exist "%THINC_DLL%" (
    echo ERROR: No se encontro Okuma.CLDATAPI.dll.
    exit /b 1
)

echo.
echo Compilando ThincBridge V3.2 - lectura y escritura, puerto 5010...
echo El compilador generara primero el EXE en TEMP y luego lo copiara a esta carpeta.
echo La compilacion no inicia el puente ni modifica variables CNC.
echo.

if exist "%TEMP_OUT%" del /f /q "%TEMP_OUT%" >nul 2>&1
"%CSC%" /nologo /target:winexe /platform:x86 /optimize+ /out:"%TEMP_OUT%" /reference:System.dll /reference:System.Xml.dll /reference:System.Windows.Forms.dll /reference:System.Runtime.Serialization.dll /reference:"%THINC_DLL%" "%SOURCE%"
if errorlevel 1 (
    echo.
    echo ERROR: La compilacion fallo. No registres el EXE en TSS.
    exit /b 1
)

if not exist "%TEMP_OUT%" (
    echo ERROR: El compilador no genero el ejecutable temporal.
    exit /b 1
)

copy /Y "%TEMP_OUT%" "%OUT%" >nul
if errorlevel 1 (
    echo ERROR: La compilacion fue correcta, pero no se pudo copiar el EXE a la carpeta del proyecto.
    echo Ejecutable temporal: %TEMP_OUT%
    exit /b 1
)

del /f /q "%TEMP_OUT%" >nul 2>&1

echo.
echo COMPILACION CORRECTA
for %%F in ("%OUT%") do echo Ejecutable: %%~fF
echo Puerto: 5010
echo Lectura individual: GET /api/common-variable?index=N
echo Lectura MTConnect: GET /api/common-variables
echo Escritura: POST /api/common-variables/write
echo Escritura habilitada cuando THINC y el listener esten inicializados.
echo.
exit /b 0
