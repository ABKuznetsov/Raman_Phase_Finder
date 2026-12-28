# Resolve storage before probing Python, extracting the seed or writing logs.
# Explicit test, portable and Sci Manager environments take precedence.
function Get-RamanStorageRoot {
    if ($env:IR_RAMAN_SCI_ROOT) { return $env:IR_RAMAN_SCI_ROOT }
    $standard = Join-Path $env:LOCALAPPDATA 'Sci'
    if (-not $env:SCI_MANAGER_ROOT) { return $standard }
    $target = $env:SCI_MANAGER_ROOT
    if ($target -notmatch '^[A-Za-z]:\\[^\\]' -or
        ($target -ne $standard -and -not [IO.Directory]::Exists($target))) {
        throw "Raman storage is unavailable. Reconnect the drive or run Custom setup. $target"
    }
    $env:IR_RAMAN_SCI_ROOT = $target
    return $target
}
