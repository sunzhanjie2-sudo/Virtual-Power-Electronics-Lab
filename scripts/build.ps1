[CmdletBinding()]
param(
    [string]$Python = (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'),
    [string]$Compiler = $env:CC,
    [ValidateSet('patch','minor','major')]
    [string]$Bump = 'patch',
    [string[]]$Change = @()
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$build = Join-Path $root '.build'
$name = '虚拟电力电子实验室'
if (-not (Test-Path -LiteralPath $Python)) {
    throw 'Set -Python to an environment with the packages in requirements.txt and PyInstaller 6.22.2.'
}
$readerDeps = Join-Path $build 'manual-deps'
if (Test-Path -LiteralPath (Join-Path $readerDeps 'tkinterweb')) {
    $env:PYTHONPATH = (@($readerDeps, $env:PYTHONPATH) | Where-Object { $_ }) -join [IO.Path]::PathSeparator
}
& $Python -c 'import tkinterweb, tkinterweb_tkhtml'
if ($LASTEXITCODE -ne 0) {
    throw 'Install the HTML reader dependencies in requirements.txt before packaging.'
}
New-Item -Path $build -ItemType Directory -Force | Out-Null
$env:PYINSTALLER_CONFIG_DIR = Join-Path $build 'pyinstaller-cache'
$env:MPLCONFIGDIR = Join-Path $build 'matplotlib-cache'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$stage = Join-Path $build 'release-metadata'
$releaseTool = Join-Path $PSScriptRoot 'release.py'
$bundle = Join-Path $build ('dist\' + $name)
$binary = Join-Path $bundle ($name + '.exe')
$parts = @(
    '-m','PyInstaller','--onedir','--windowed','--noconfirm',
    '--name',$name,
    '--specpath',$build,
    '--workpath',(Join-Path $build 'work'),
    '--distpath',(Join-Path $build 'dist'),
    '--version-file',(Join-Path $stage 'version_info.txt'),
    '--add-data',((Join-Path $stage 'release_history.json') + ':sampling/assets'),
    '--add-data',((Join-Path $root 'sampling\assets\sampling_methods.html') + ':sampling/assets'),
    '--add-data',((Join-Path $root 'sampling\assets\help') + ':sampling/assets/help'),
    '--add-data',((Join-Path $root 'sampling\assets\controller_c99') + ':sampling/assets/controller_c99'),
    '--add-data',((Join-Path $root 'sampling\assets\controller_sil') + ':sampling/assets/controller_sil'),
    '--add-data',((Join-Path $build 'controller-sil') + ':sampling/assets/controller_sil/runtime'),
    '--collect-all','tkinterweb','--collect-all','tkinterweb_tkhtml',
    '--copy-metadata','tkinterweb','--copy-metadata','tkinterweb-tkhtml',
    '--exclude-module','pytest',
    '--exclude-module','PySide6',
    '--exclude-module','PyQt5',
    '--exclude-module','PyQt6'
)
$examples = Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $root 'sampling\assets\help\examples.json') | ConvertFrom-Json
foreach ($item in $examples) {
    $relative = '示例/' + $item[1]
    $parts += @('--add-data', ((Join-Path $root $relative) + ':' + (Split-Path -Parent $relative)))
}
$parts += (Join-Path $root 'sampling_app.py')
try {
    $buildLock = [IO.File]::Open((Join-Path $build 'release.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
} catch [IO.IOException] {
    throw "无法锁定发行构建目录 $build。$($_.Exception.Message)"
}
Push-Location -LiteralPath $root
try {
    $prepare = @('prepare','--stage',$stage,'--bump',$Bump)
    foreach ($note in $Change) { $prepare += "--note=$note" }
    & $Python -X utf8 $releaseTool @prepare
    if ($LASTEXITCODE -ne 0) { throw '无法准备版本记录。' }
    if ($Compiler) { $env:CC = $Compiler }
    & $Python -m sampling.native_controller --build-hosts (Join-Path $build 'controller-sil')
    if ($LASTEXITCODE -ne 0) { throw "C controller build exited with $LASTEXITCODE." }
    & $Python @parts
    if ($LASTEXITCODE -ne 0) { throw "Packaging exited with $LASTEXITCODE." }
    $history = Get-Content -Raw -Encoding utf8 -LiteralPath (Join-Path $stage 'release_history.json') | ConvertFrom-Json
    $expected = $history.releases[0].version
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($binary)
    if ($info.ProductVersion -ne $expected -or $info.FileVersion -ne $expected) {
        throw "EXE 的产品版本或文件版本与 v$expected 不一致。"
    }
    & $Python -X utf8 $releaseTool finish --stage $stage --package $bundle
    if ($LASTEXITCODE -ne 0) { throw '发行包未通过版本核对。' }
} finally {
    Pop-Location
    $buildLock.Dispose()
}
Write-Output $binary
