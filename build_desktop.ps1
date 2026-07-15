$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command pyinstaller -ErrorAction SilentlyContinue)) {
    Write-Host "正在安装 PyInstaller..."
    python -m pip install --disable-pip-version-check pyinstaller
}

pyinstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "XuguangTodo" `
    --add-data "index.html;." `
    --add-data "static;static" `
    desktop.pyw

Write-Host "Build complete: $PSScriptRoot\dist\XuguangTodo.exe"
