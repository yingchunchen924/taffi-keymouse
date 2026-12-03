param(
    [switch]$UpdateDesktopShortcut
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Work = Join-Path $Root "_build"
$Dist = Join-Path $Work "dist"
$DisplayName = -join ([char[]](0x5854, 0x83F2, 0x952E, 0x9F20))
$ToolsDirName = -join ([char[]](0x5DE5, 0x5177))
$OutPath = Join-Path $Root "${DisplayName}3.3.3.exe"

New-Item -ItemType Directory -Force -Path $Work | Out-Null
python -m PyInstaller `
  --noconfirm `
  --clean `
  --onefile `
  --windowed `
  --name "TaffiKeyboardMouse3" `
  --icon (Join-Path $Root "assets\taffi_icon.ico") `
  --add-data "$Root\assets;assets" `
  --hidden-import win32api `
  --hidden-import win32con `
  --hidden-import win32gui `
  --hidden-import win32process `
  --hidden-import win32timezone `
  --hidden-import win32ui `
  --hidden-import pywintypes `
  --distpath $Dist `
  --workpath $Work `
  --specpath $Work `
  (Join-Path $Root "main.py")

if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

Copy-Item -LiteralPath (Join-Path $Dist "TaffiKeyboardMouse3.exe") -Destination $OutPath -Force

if ($UpdateDesktopShortcut) {
  $ShortcutPath = Join-Path ([Environment]::GetFolderPath("Desktop")) (Join-Path $ToolsDirName "${DisplayName}.lnk")
  if (Test-Path -LiteralPath $ShortcutPath) {
    $Shell = New-Object -ComObject WScript.Shell
    $Shortcut = $Shell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $OutPath
    $Shortcut.Arguments = ""
    $Shortcut.WorkingDirectory = $Root
    $Shortcut.IconLocation = "$(Join-Path $Root "assets\taffi_icon.ico"),0"
    $Shortcut.Save()
  }
}

Write-Host "Build succeeded: $OutPath"
