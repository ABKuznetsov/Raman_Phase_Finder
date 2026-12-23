[CmdletBinding()]
param([string]$Compiler = (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'))

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$root = (Get-Item -LiteralPath "$PSScriptRoot\..\..").FullName
$app = Join-Path $root 'prog'
$src = Join-Path $app 'Vibrational_Finder\vibrational_finder'
$manifest = Get-Content -LiteralPath "$app\toolkit\manifest.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$version = $manifest.apps.ir_raman_phase_finder.version
if ($version -notmatch '^\d+\.\d+\.\d+$' -or
    $version -ne (Get-Content -LiteralPath "$app\Vibrational_Finder\app.json" -Raw | ConvertFrom-Json).version -or
    (Get-Content -LiteralPath "$src\metadata.py" -Raw) -notmatch ('(?m)^APP_VERSION = "' + [regex]::Escape($version) + '"')) {
    throw 'Raman version mismatch.'
}
function Assert-PinnedAsset([string]$File, [string]$Digest) {
    $actual = (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash
    if ($Digest -ne $actual) { throw "SHA-256 mismatch: $File" }
    Write-Host "Verified $([IO.Path]::GetFileName($File))"
}

$target = (Get-Content -LiteralPath "$app\toolkit\python-target.txt" -Raw).Trim()
if ($target -ne 'x86_64-pc-windows-msvc') { throw 'Expected the Windows x64 Python archive.' }
$pin = @(Get-Content -LiteralPath "$app\toolkit\python-seeds.txt" | Where-Object { $_ -like "$target *" })
if ($pin.Count -ne 1) { throw 'Missing or duplicate Windows Python pin.' }
Assert-PinnedAsset "$app\toolkit\python.tar.gz" ($pin[0] -split '\s+')[1]
$runtime = Get-Content -LiteralPath "$src\core\scientific_core_runtime.py" -Raw
$coreVersion = [regex]::Match($runtime, '(?m)^CORE_VERSION = "([0-9.a-z]+)"').Groups[1].Value
$coreHash = [regex]::Match($runtime, '(?m)^_WHEEL_SHA256 = "([0-9a-f]{64})"').Groups[1].Value
$core = "scientific_core-$coreVersion-py3-none-any.whl"
Assert-PinnedAsset "$src\resources\$core" $coreHash
$components = Get-Content -LiteralPath "$app\toolkit\components.json" -Raw | ConvertFrom-Json
$pluginDir = Join-Path $root 'plugins'
if (-not (Test-Path -LiteralPath $pluginDir -PathType Container)) { $pluginDir = $root }
foreach ($key in 'qt','ru') {
    $asset = $components.$key
    if ($asset.name -ne "Raman-$key-$version.zip") { throw "Incompatible $key component." }
    $zip = Join-Path $pluginDir $asset.name
    if ((Get-Item -LiteralPath $zip).Length -ne $asset.size_bytes) { throw "Size mismatch: $zip" }
    Assert-PinnedAsset $zip $asset.sha256
}

$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $Compiler -PathType Leaf)) { throw "Inno Setup 6 not found: $Compiler" }
$build = [IO.Directory]::CreateDirectory("$PSScriptRoot\build").FullName
$launcher = Join-Path $build 'Raman Phase Finder.exe'
$attributes = Join-Path $build 'Version.cs'
[IO.File]::WriteAllText($attributes, ('[assembly: System.Reflection.AssemblyVersion("' + $version + '.0")]'))
& $csc /nologo /target:winexe /platform:x64 /optimize+ /reference:System.Windows.Forms.dll "/win32icon:$app\icon.ico" "/out:$launcher" "$PSScriptRoot\Launcher.cs" $attributes
if ($LASTEXITCODE -ne 0) { throw 'Windowed launcher compilation failed.' }
$helper = Join-Path $build 'RamanPluginInstall.exe'
& $csc /nologo /target:winexe /platform:x64 /optimize+ "/win32icon:$app\icon.ico" "/out:$helper" "$PSScriptRoot\PluginInstall.cs" $attributes
if ($LASTEXITCODE -ne 0) { throw 'Plugin installer compilation failed.' }
& $Compiler /Q "/DVersion=$version" "/DLauncher=$launcher" "/DPluginInstaller=$helper" "/DPluginDir=$pluginDir" "/DCore=$core" "$PSScriptRoot\Raman.iss"
if ($LASTEXITCODE -ne 0) { throw 'Windows installer compilation failed.' }
$setup = Get-Item -LiteralPath "$root\dist\Raman-Phase-Finder-$version-Windows-x64-Setup.exe"
$sha = (Get-FileHash -LiteralPath $setup.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText(($setup.FullName + '.sha256'), ($sha + '  ' + $setup.Name + [Environment]::NewLine))
Write-Host "$($setup.FullName) ($($setup.Length) bytes) $sha"
