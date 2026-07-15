param([switch]$EnableStartup)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$exe = Join-Path $PSScriptRoot "dist\XuguangTodo.exe"
$shell = New-Object -ComObject WScript.Shell
$shortcutPath = Join-Path ([Environment]::GetFolderPath("Desktop")) "Xuguang Todo.lnk"
$shortcut = $shell.CreateShortcut($shortcutPath)

if (Test-Path $exe) {
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = Split-Path $exe
} else {
    $pythonw = Join-Path (Split-Path (Get-Command python).Source) "pythonw.exe"
    $shortcut.TargetPath = $pythonw
    $shortcut.Arguments = '"' + (Join-Path $PSScriptRoot "desktop.pyw") + '"'
    $shortcut.WorkingDirectory = $PSScriptRoot
}

$shortcut.Description = "Xuguang smart todo"
$shortcut.Save()

if ($EnableStartup) {
    $runPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
    $command = if (Test-Path $exe) { '"' + $exe + '"' } else { '"' + $shortcut.TargetPath + '" ' + $shortcut.Arguments }
    Set-ItemProperty -Path $runPath -Name "XuguangTodo" -Value $command
}

Write-Host "Desktop shortcut created: $shortcutPath"
if ($EnableStartup) { Write-Host "Startup enabled." }
