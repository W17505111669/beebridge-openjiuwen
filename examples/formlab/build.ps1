param([string]$OutDir = (Join-Path $PSScriptRoot 'dist'))
$ErrorActionPreference = 'Stop'
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $csc)) { throw 'Requires Windows x64 and .NET Framework 4.8.' }
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path
Add-Type -AssemblyName System.Drawing
$bitmap = [Drawing.Bitmap]::new(64,64)
$graphics = [Drawing.Graphics]::FromImage($bitmap)
$graphics.Clear([Drawing.ColorTranslator]::FromHtml('#087F72'))
$graphics.FillRectangle([Drawing.Brushes]::White,12,12,40,8)
$graphics.FillRectangle([Drawing.Brushes]::White,12,26,11,26)
$graphics.FillRectangle([Drawing.Brushes]::White,29,26,23,10)
$graphics.FillRectangle([Drawing.Brushes]::PaleTurquoise,29,42,23,10)
$icon=[Drawing.Icon]::FromHandle($bitmap.GetHicon())
$path=Join-Path $OutDir 'FormLab.ico'
$stream=[IO.File]::Create($path)
try { $icon.Save($stream) } finally { $stream.Dispose(); $icon.Dispose(); $graphics.Dispose(); $bitmap.Dispose() }
Push-Location $PSScriptRoot
try {
    $embedded = foreach ($folder in 'templates','cases','flows') {
        foreach ($item in Get-ChildItem -Path "$folder\*.json") {
            "/resource:$folder\$($item.Name),$folder.$($item.Name)"
        }
    }
    & $csc /nologo /codepage:65001 /optimize+ /platform:x64 /target:winexe "/out:$OutDir\FormLabPro.exe" "/win32icon:$path" /win32manifest:app.manifest /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.Web.Extensions.dll @embedded *.cs
    if ($LASTEXITCODE) { throw 'Build failed' }
    if (Test-Path README.md) { Copy-Item -LiteralPath README.md -Destination $OutDir }
} finally { Pop-Location }
