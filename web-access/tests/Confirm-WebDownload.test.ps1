# Run only against synthetic files in a new private test directory.
$ErrorActionPreference = 'Stop'
$verify = Join-Path $PSScriptRoot '..\scripts\Confirm-WebDownload.ps1'
$root = Join-Path ([IO.Path]::GetTempPath()) ('web-download-' + [guid]::NewGuid().ToString('N'))
$inbox = [IO.Directory]::CreateDirectory((Join-Path $root 'inbox')).FullName
$out = [IO.Directory]::CreateDirectory((Join-Path $root 'out')).FullName
$source = Join-Path $inbox 'a+b.bin'
$target = Join-Path $out 'one\a b.bin'
$entry = @{ id='101'; path='one/a b.bin'; bytes=3 }
$receipt = @{ id='101'; file='a+b.bin'; state='complete'; url='https://test.invalid/?sign=REDACT_ME' }

function Assert-DownloadState($result, $expected) {
    if ($result.state -cne $expected -or ($result | ConvertTo-Json -Compress) -match 'REDACT_ME') {
        throw ('Expected ' + $expected + ', got ' + $result.state)
    }
}
function Test-DownloadReceipt($expected) {
    Assert-DownloadState (& $verify -Entry $entry -DestinationRoot $out -DownloadRoot $inbox -Receipt $receipt) $expected
}

try {
    [IO.File]::WriteAllText($source, 'abc')
    $sha = (Get-FileHash -LiteralPath $source).Hash
    $md5 = (Get-FileHash -LiteralPath $source -Algorithm MD5).Hash
    Assert-DownloadState (& $verify -Entry $entry -DestinationRoot $out) 'missing'
    Assert-DownloadState (& $verify -Directory 'empty/sub' -DestinationRoot $out) 'directory_ready'
    if (![IO.Directory]::Exists((Join-Path $out 'empty\sub'))) { throw 'Missing empty directory' }
    foreach ($bad in @('../escape', 'C:/bad', 'nul.bin', 'case./a', 'x:stream', 'a\b', '/a', 'a//b')) {
        $entry.path = $bad
        Test-DownloadReceipt 'unsafe_path'
    }
    $entry.path = 'one/a b.bin'
    $receipt.id = '102'
    Test-DownloadReceipt 'source_mismatch'
    $receipt.id = '101'
    $receipt.state = 'waiting_save'
    Test-DownloadReceipt 'pending'
    $receipt.state = 'complete'
    $receipt.file = 'a+b.bin.crdownload'
    [IO.File]::Copy($source, (Join-Path $inbox $receipt.file))
    Test-DownloadReceipt 'pending'
    $receipt.file = 'a+b.bin'
    $lock = [IO.File]::Open($source, 'Open', 'ReadWrite', 'Read')
    try { Test-DownloadReceipt 'busy_or_unreadable' } finally { $lock.Dispose() }
    $entry.bytes = 4
    Test-DownloadReceipt 'size_mismatch'
    $entry.bytes = 3
    $entry.md5 = '0' * 32
    Test-DownloadReceipt 'hash_mismatch'
    if ([IO.File]::Exists($target)) { throw 'Premature copy' }
    $entry.md5 = $md5
    Test-DownloadReceipt 'verified'
    if ((Get-FileHash -LiteralPath $target).Hash -ne $sha) { throw 'Copy differs' }
    Assert-DownloadState (& $verify -Entry $entry -DestinationRoot $out) 'verified'
    $entry.Remove('md5')
    Assert-DownloadState (& $verify -Entry $entry -DestinationRoot $out) 'unverified_existing'
    Test-DownloadReceipt 'verified'
    $entry.sha256 = $sha
    [IO.File]::WriteAllText($target, 'xyz')
    Test-DownloadReceipt 'hash_mismatch'
    if ([IO.File]::ReadAllText($target) -ne 'xyz') { throw 'Overwrote conflicting target' }
    $entry.path = 'two/a b.bin'
    Test-DownloadReceipt 'verified'
    if (![IO.File]::Exists($source)) { throw 'Removed browser file' }
    'Windows download verification passed'
} finally {
    $full = [IO.Path]::GetFullPath($root)
    if ([IO.Path]::GetDirectoryName($full) -ne [IO.Path]::GetTempPath().TrimEnd('\') -or
        [IO.Path]::GetFileName($full) -notmatch '^web-download-[a-f0-9]{32}$') { throw 'Unexpected test path' }
    $items = @((Get-Item -LiteralPath $full -Force)) + @(Get-ChildItem -LiteralPath $full -Force -Recurse)
    foreach ($item in $items) {
        if ($item.LinkType -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Unexpected link' }
        if (!$item.PSIsContainer) { [IO.File]::Open($item.FullName, 'Open', 'Read', 'None').Dispose() }
    }
    Remove-Item -LiteralPath $full -Recurse -Force
    if (Test-Path -LiteralPath $full) { throw 'Test directory retained' }
}
