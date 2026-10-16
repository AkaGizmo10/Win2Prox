# Build Win2Prox.exe con PyInstaller (ejecutar en Windows)
py -3.11 -m pip install --upgrade pip
py -3.11 -m pip install -r requirements.txt pyinstaller
$extra = @()
if (Test-Path "assets\logo.ico") { $extra += "--icon", "assets\logo.ico" }
if (Test-Path "assets\logo.png") { $extra += "--add-data", "assets;assets" }
if (Test-Path "version_info.txt") { $extra += "--version-file", "version_info.txt" }
py -3.11 -m PyInstaller --noconfirm --onefile --windowed --name Win2Prox --uac-admin @extra src\main.py
Write-Host "EXE en dist\Win2Prox.exe - ejecútalo como Administrador"
