# Windows seed discovery. No application, package or release policy lives here.
$ErrorActionPreference = 'Stop'
$build = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').CurrentBuildNumber
if (-not [Environment]::Is64BitOperatingSystem -or [int]$build -lt 17763) {
    throw 'Raman needs Windows 10 version 1809 or later, or Windows 11 (x64).'
}
$root = Split-Path -Parent $PSScriptRoot
$sci = if ($env:IR_RAMAN_SCI_ROOT) { $env:IR_RAMAN_SCI_ROOT } else { Join-Path $env:LOCALAPPDATA 'Sci' }
$profileRoot = Join-Path $sci 'apps\Raman Phase Finder'
$cache = if ($env:IR_RAMAN_PHASE_FINDER_CACHE_DIR) { $env:IR_RAMAN_PHASE_FINDER_CACHE_DIR } else { Join-Path $profileRoot 'data\cache' }
$env:TEMP = $env:TMP = [IO.Directory]::CreateDirectory((Join-Path $cache 'temp')).FullName
$bootstrap = Join-Path $PSScriptRoot 'raman_bootstrap.py'
$probe = Join-Path $PSScriptRoot 'seed_probe.py'
$choices = @($env:RAMAN_BOOTSTRAP_PYTHON)
if (Test-Path -LiteralPath $sci -PathType Container) {
    $shared = foreach ($folder in Get-ChildItem -LiteralPath $sci -Filter 'env*' -Directory | Sort-Object Name) {
        $homeDir = $folder.FullName
        if ($folder.Name -match '^env([-_]?3\.?1[1-5])?$' -and -not $folder.LinkType -and
            ($folder.Name -eq 'env' -or (Test-Path -LiteralPath "$homeDir\pyvenv.cfg" -PathType Leaf)) -and
            -not (Test-Path -LiteralPath "$homeDir\.installing")) {
            "$homeDir\Scripts\python.exe"
            if ($folder.Name -eq 'env') { "$homeDir\python.exe" }
        }
    }
    $choices += @($shared)
}
$choices += "$sci\python\python.exe"
foreach ($version in '314','313','312','311','315') {
    $choices += "$env:LOCALAPPDATA\Programs\Python\Python$version\python.exe"
    $choices += "$env:ProgramFiles\Python$version\python.exe"
}
if (Test-Path -LiteralPath "$sci\runtimes" -PathType Container) {
    foreach ($runtime in Get-ChildItem -LiteralPath "$sci\runtimes" -Directory) {
        if ($runtime.Name -match '^python-3\.(11|12|13|14|15)\.\d+-amd64$' -and -not $runtime.LinkType) {
            $choices += Join-Path $runtime.FullName 'python.exe'
        }
    }
}
# List installed interpreters only. Requesting missing versions via py -3.x
# can trigger a system installation before the user has chosen any features.
if (Get-Command py.exe -ErrorAction SilentlyContinue) {
    try {
        foreach ($entry in (& py.exe -0p 2>$null)) {
            if ($entry -match '^\s*-\S+\s+\*?\s*([A-Za-z]:\\.+\\python\.exe)\s*$') {
                $choices += $Matches[1]
            }
        }
    } catch { }
}
$choices += @(Get-Command python.exe -All -ErrorAction SilentlyContinue |
              Where-Object { $_.Source -notlike '*\WindowsApps\*' } | ForEach-Object { $_.Source })
# A new full installation needs the exact ABI of its offline wheels. Never
# replace an existing Sci environment or override an explicitly selected seed.
$full = Test-Path -LiteralPath "$PSScriptRoot\offline-runtime.json" -PathType Leaf
if ($env:RAMAN_USE_PACKAGED_PYTHON -eq '1' -or
    ($full -and -not $env:RAMAN_BOOTSTRAP_PYTHON -and -not (Test-Path -LiteralPath "$sci\env"))) {
    $choices = @()
}
# The bootstrap interpreter may have Tk but no Qt. Let Raman try the other
# installed interpreters before preparing any private environment.
$choices = @($choices | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -Unique)
$env:RAMAN_DISCOVERED_PYTHONS = $choices -join [IO.Path]::PathSeparator
$seed = $null
$preferred = $false
foreach ($candidate in $choices) {
    try { & $candidate -IB $probe 2>$null } catch { continue }
    if ($LASTEXITCODE -eq 0) { $seed = $candidate; $preferred = $true; break }
    if ($LASTEXITCODE -eq 3 -and -not $seed) { $seed = $candidate }
}
if (-not $preferred -and (Test-Path -LiteralPath "$PSScriptRoot\python.tar.gz")) {
    $env:RAMAN_PYTHON_ARCHIVE = "$PSScriptRoot\python.tar.gz"
    $seed = $null
}
if (-not $seed) {
    # The Windows installer targets x64 (also supported under x64 emulation).
    $pins = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'python-seeds.txt')
    $line = $pins | Where-Object { $_ -like 'x86_64-pc-windows-msvc *' }
    if ($line -notmatch '^\S+ ([a-f0-9]{64}) (https://\S+|bundled)$') { throw 'Missing Windows Python pin.' }
    $sha = $Matches[1]
    $url = $Matches[2]
    # A clean offline machine can use the shipped CPython directly as Sci/env.
    # Never overlay an existing environment or replace another application's Python.
    $target = Join-Path $sci 'env'
    if ((Test-Path -LiteralPath $target) -and
        -not (Test-Path -LiteralPath (Join-Path $target 'python.exe') -PathType Leaf)) {
        $target = Join-Path $profileRoot "python\$sha"
    }
    $seed = Join-Path $target 'python.exe'
    if (Test-Path -LiteralPath $target) {
        try {
            & $seed -IB $probe
            if ($LASTEXITCODE -ne 0) { throw 'Python self-check failed.' }
        } catch { throw "Damaged Python. Move $target aside and launch Raman again." }
    } else {
        $stage = Join-Path $env:TEMP ([guid]::NewGuid().ToString('N'))
        $archive = Join-Path $stage 'seed.tar.gz'
        [IO.Directory]::CreateDirectory($stage) | Out-Null
        try {
            if ($env:RAMAN_PYTHON_ARCHIVE) {
                Copy-Item -LiteralPath $env:RAMAN_PYTHON_ARCHIVE -Destination $archive
            } elseif ($url -eq 'bundled' -or $env:IR_RAMAN_OFFLINE -match '^\s*(1|yes|true|on)\s*$') {
                throw 'Offline: supply RAMAN_PYTHON_ARCHIVE.'
            } else {
                [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
                Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $archive -TimeoutSec 300
            }
            # Also works when a parent process supplies a different PSModulePath.
            $hasher = [Security.Cryptography.SHA256]::Create()
            $stream = [IO.File]::OpenRead($archive)
            try { $actual = [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-', '') }
            finally { $stream.Dispose(); $hasher.Dispose() }
            if ($actual -ne $sha) {
                throw 'Python SHA-256 mismatch.'
            }
            & "$env:SystemRoot\System32\tar.exe" -xzf $archive -C $stage
            if ($LASTEXITCODE) { throw 'Cannot unpack Python.' }
            & "$stage\python\python.exe" -IB $probe
            if ($LASTEXITCODE) { throw 'Python self-check failed.' }
            [IO.Directory]::CreateDirectory((Split-Path -Parent $target)) | Out-Null
            try { [IO.Directory]::Move("$stage\python", $target) }
            catch { if (-not (Test-Path -LiteralPath $seed)) { throw } }
        } finally {
            Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
& $seed -B $bootstrap @args
exit $LASTEXITCODE
