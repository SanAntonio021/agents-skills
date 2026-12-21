# Windows PowerShell 5.1+. Pass objects in memory, never URLs or browser dumps on the command line.
param(
    [Parameter(Mandatory)] [string]$DestinationRoot,
    [Parameter(Mandatory, ParameterSetName='File')] $Entry,
    [Parameter(ParameterSetName='File')] [string]$DownloadRoot,
    [Parameter(ParameterSetName='File')] $Receipt,
    [Parameter(Mandatory, ParameterSetName='Directory')] [string]$Directory
)
$ErrorActionPreference = 'Stop'

function Get-DownloadResult([string]$state, [string]$digest) {
    $result = [ordered]@{ state = $state }
    if ($digest) {
        $result.bytes = [long]$Entry.bytes
        $result.sha256 = $digest
    }
    [pscustomobject]$result
}

function Test-DownloadItem([string]$path) {
    try { $attrs = [IO.File]::GetAttributes($path) }
    catch [IO.FileNotFoundException] { return $false }
    catch [IO.DirectoryNotFoundException] { return $false }
    if ($attrs -band [IO.FileAttributes]::ReparsePoint) { throw 'unsafe_path' }
    return $true
}

function Get-DownloadPath([string]$root, $relative, [switch]$CreateDirectory) {
    if ($root -notmatch '^[a-z]:[\\/]' -or $relative -isnot [string]) { throw 'unsafe_path' }
    $path = [IO.Path]::GetFullPath($root)
    for ($parent = [IO.DirectoryInfo]::new($path); $parent; $parent = $parent.Parent) {
        if (!(Test-DownloadItem $parent.FullName) -or !$parent.Exists) { throw 'unsafe_path' }
    }
    foreach ($part in $relative.Split('/')) {
        if (!$part -or $part -match '[<>:\x22\\|?*\x00-\x1f]|[ .]\z' -or
            $part -match '^(con|prn|aux|nul|com[1-9\u00b9\u00b2\u00b3]|lpt[1-9\u00b9\u00b2\u00b3]) *(\.|$)') {
            throw 'unsafe_path'
        }
        $path = [IO.Path]::Combine($path, $part)
        $exists = Test-DownloadItem $path
        if ($CreateDirectory -and !$exists) {
            [void][IO.Directory]::CreateDirectory($path)
            [void](Test-DownloadItem $path)
        }
    }
    if ($CreateDirectory -and ![IO.Directory]::Exists($path)) { throw 'conflict' }
    return $path
}

function Get-DownloadDigest([string]$path) {
    if ($path -match '\.(crdownload|part|partial|tmp)\z') { throw 'pending' }
    if (!(Test-DownloadItem $path)) { throw 'missing' }
    if ([IO.Directory]::Exists($path)) { throw 'conflict' }
    try { $stream = [IO.File]::Open($path, 'Open', 'Read', 'None') }
    catch [IO.IOException] { throw 'busy_or_unreadable' }
    try {
        if ($stream.Length -ne $Entry.bytes) { throw 'size_mismatch' }
        if ($Entry.md5) {
            if ((Get-FileHash -InputStream $stream -Algorithm MD5).Hash -ne $Entry.md5) { throw 'hash_mismatch' }
            $stream.Position = 0
        }
        $hash = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash
        if ($Entry.sha256 -and $hash -ne $Entry.sha256) { throw 'hash_mismatch' }
        return $hash
    } finally { $stream.Dispose() }
}

try {
    if ($PSCmdlet.ParameterSetName -eq 'Directory') {
        [void](Get-DownloadPath $DestinationRoot $Directory -CreateDirectory)
        return Get-DownloadResult 'directory_ready'
    }
    if ($Entry.id -isnot [string] -or !$Entry.id.Trim() -or
        ($Entry.bytes -isnot [long] -and $Entry.bytes -isnot [int]) -or $Entry.bytes -lt 0 -or
        ($null -ne $Entry.md5 -and ($Entry.md5 -isnot [string] -or $Entry.md5 -notmatch '^[a-f0-9]{32}\z')) -or
        ($null -ne $Entry.sha256 -and ($Entry.sha256 -isnot [string] -or $Entry.sha256 -notmatch '^[a-f0-9]{64}\z'))) {
        throw 'invalid_entry'
    }
    $target = Get-DownloadPath $DestinationRoot $Entry.path
    if ($target -match '\.(crdownload|part|partial|tmp)\z') { throw 'pending' }
    $existing = Test-DownloadItem $target
    if ($existing) {
        $hash = Get-DownloadDigest $target
        if ($Entry.md5 -or $Entry.sha256) { return Get-DownloadResult 'verified' $hash }
        if (!$Receipt) { throw 'unverified_existing' }
    }
    if (!$Receipt) { throw 'missing' }
    if ($Receipt.id -isnot [string] -or ![string]::Equals($Receipt.id, $Entry.id, 'Ordinal')) { throw 'source_mismatch' }
    if ($Receipt.state -isnot [string] -or $Receipt.state -cne 'complete') { throw 'pending' }
    if ($Receipt.file -isnot [string] -or $Receipt.file.Contains('/')) { throw 'unsafe_path' }
    $source = Get-DownloadPath $DownloadRoot $Receipt.file
    $digest = Get-DownloadDigest $source
    if (!$existing) {
        $slash = $Entry.path.LastIndexOf('/')
        if ($slash -ge 0) { [void](Get-DownloadPath $DestinationRoot $Entry.path.Substring(0, $slash) -CreateDirectory) }
        # Copy the whole file (including Windows security streams), never replace a target.
        [IO.File]::Copy($source, $target, $false)
        $hash = Get-DownloadDigest $target
    }
    if ($hash -ne $digest) { throw 'hash_mismatch' }
    Get-DownloadResult 'verified' $hash
} catch {
    # No raw paths, exception details, headers, URLs, or untrusted strings in tool output.
    $code = $_.Exception.Message
    if ($code -cnotin @('unsafe_path','conflict','pending','missing','busy_or_unreadable','size_mismatch',
                        'hash_mismatch','invalid_entry','source_mismatch','unverified_existing')) { $code = 'io_error' }
    Get-DownloadResult $code
}
