#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$SelectionPath,
    [Parameter(Mandatory)]
    [string]$OutputPath
)

$ErrorActionPreference = 'Stop'
try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -and ((Get-Variable IsWindows -ValueOnly -ErrorAction SilentlyContinue) -ne $true)) { throw 'This tool requires Windows and PowerShell 5.1 or later.' }
    Import-Module (Join-Path $PSScriptRoot 'StorageCleanup.psm1') -Force
    $result = New-StorageCleanupManifest -SelectionPath $SelectionPath -OutputPath $OutputPath
    $result | ConvertTo-Json -Depth 16
    exit $result.exitCode
}
catch {
    [Console]::Error.WriteLine((@{
        mode = 'Manifest'
        outcome = 'blocked'
        exitCode = 1
        error = $_.Exception.Message
    } | ConvertTo-Json -Compress))
    exit 1
}
