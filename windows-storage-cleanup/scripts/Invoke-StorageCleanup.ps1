#requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Check', 'Execute', 'Resume', 'Status', 'Verify')]
    [string]$Mode = 'Check',
    [Parameter(Mandatory)]
    [string]$ManifestPath,
    [string]$StateDirectory,
    [string[]]$ItemIds
)

$ErrorActionPreference = 'Stop'
try {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -and ((Get-Variable IsWindows -ValueOnly -ErrorAction SilentlyContinue) -ne $true)) { throw 'This tool requires Windows and PowerShell 5.1 or later.' }
    Import-Module (Join-Path $PSScriptRoot 'StorageCleanup.psm1') -Force
    $arguments = @{ Mode = $Mode; ManifestPath = $ManifestPath }
    if ($StateDirectory) { $arguments.StateDirectory = $StateDirectory }
    if ($PSBoundParameters.ContainsKey('ItemIds')) { $arguments.ItemIds = @($ItemIds | ForEach-Object { $_.Split(',') }) }
    $result = Invoke-StorageCleanup @arguments
    $result | ConvertTo-Json -Depth 32
    exit $result.exitCode
}
catch {
    [Console]::Error.WriteLine((@{
        mode = $Mode
        outcome = 'blocked'
        exitCode = 1
        error = $_.Exception.Message
    } | ConvertTo-Json -Compress))
    exit 1
}
