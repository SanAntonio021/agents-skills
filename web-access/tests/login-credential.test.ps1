[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$helper = Join-Path (Split-Path $PSScriptRoot -Parent) 'scripts/login-credential.ps1'
$root = Join-Path ([IO.Path]::GetTempPath()) ('web-access-credential-test-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path $root)

# Only synthetic in-memory credentials are used. No native dialog or real store.
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Security;
using System.Text;
public static class WebAccessCredentialStore {
  public static Dictionary<string, byte[]> Entries = new Dictionary<string, byte[]>();
  public static string EnteredAccount = "fixture-user";
  public static string EnteredPassword = "fixture-only";
  public static bool Cancel = false;
  public static SecureString Prompt(string origin, ref string user) {
    if (Cancel) return null;
    user = EnteredAccount;
    SecureString value = new SecureString();
    foreach (char c in EnteredPassword) value.AppendChar(c);
    return value;
  }
  public static void Write(string key, string user, string origin, IntPtr data, int chars) {
    byte[] value = new byte[chars * 2];
    Marshal.Copy(data, value, 0, value.Length);
    Entries[key] = value;
  }
}
'@

function Assert-CredentialTest([bool]$Condition, [string]$Message) {
  if (-not $Condition) { throw $Message }
}
function Write-CredentialFixture([string]$Name, [string]$Value) {
  $path = Join-Path $root $Name
  [IO.File]::WriteAllText($path, $Value, [Text.UTF8Encoding]::new($false))
  return $path
}

try {
  $origin = 'https://credential-fixture.invalid'
  $key = 'web-access/login|' + $origin + '|fixture-user'
  $accountPath = Write-CredentialFixture 'account' 'fixture-user'
  $expected = '  fixture-password ' + [char]0x5BC6 + [char]0x7801 + '  '
  $passwordPath = Write-CredentialFixture 'password' $expected
  $output = (& $helper -Action Import -Origin $origin -AccountFile $accountPath -PasswordFile $passwordPath | Out-String)
  Assert-CredentialTest ([Text.Encoding]::Unicode.GetString([WebAccessCredentialStore]::Entries[$key]) -ceq $expected) 'Password whitespace or Unicode changed.'
  Assert-CredentialTest (-not (Test-Path -LiteralPath $accountPath)) 'Account input survived import.'
  Assert-CredentialTest (-not (Test-Path -LiteralPath $passwordPath)) 'Password input survived import.'
  Assert-CredentialTest (-not $output.Contains($expected)) 'Password appeared in output.'
  Assert-CredentialTest (-not $output.Contains('fixture-user')) 'Unmasked account appeared in output.'
  [WebAccessCredentialStore]::Entries.Clear()

  $accountPath = Write-CredentialFixture 'account' 'fixture-user'
  $passwordPath = Write-CredentialFixture 'password' ''
  $failed = $false
  try { & $helper -Action Import -Origin $origin -AccountFile $accountPath -PasswordFile $passwordPath | Out-Null }
  catch { $failed = $true }
  Assert-CredentialTest $failed 'Empty password was accepted.'
  Assert-CredentialTest ([WebAccessCredentialStore]::Entries.Count -eq 0) 'Failed import changed credentials.'
  Assert-CredentialTest (-not (Test-Path -LiteralPath $passwordPath)) 'Failed import retained private input.'

  $output = (& $helper -Action Prompt -Origin $origin | Out-String)
  Assert-CredentialTest ([WebAccessCredentialStore]::Entries.ContainsKey($key)) 'Prompt did not save the entered account.'
  Assert-CredentialTest (-not $output.Contains('fixture-only')) 'Prompt exposed its password.'
  [WebAccessCredentialStore]::Entries.Clear()

  [WebAccessCredentialStore]::Cancel = $true
  & $helper -Action Prompt -Origin $origin | Out-Null
  Assert-CredentialTest ([WebAccessCredentialStore]::Entries.Count -eq 0) 'Cancellation saved a credential.'
  [WebAccessCredentialStore]::Cancel = $false

  $failed = $false
  try { & $helper -Action Prompt -Origin $origin -Account 'different-account' | Out-Null }
  catch { $failed = $true }
  Assert-CredentialTest $failed 'Unexpected account change was accepted.'
  Assert-CredentialTest ([WebAccessCredentialStore]::Entries.Count -eq 0) 'Unexpected account overwrote credentials.'

  $failed = $false
  try { & $helper -Action Prompt -Origin 'http://credential-fixture.invalid' | Out-Null }
  catch { $failed = $true }
  Assert-CredentialTest $failed 'HTTP origin was accepted.'
  Write-Output 'Credential tests passed: private-file import, Unicode, whitespace, cleanup, prompt, cancellation, account mismatch and HTTPS validation.'
} finally {
  [WebAccessCredentialStore]::Entries.Clear()
  $resolved = [IO.Path]::GetFullPath($root)
  $temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
  if (-not $resolved.StartsWith($temp, [StringComparison]::OrdinalIgnoreCase)) { throw 'Test directory escaped TEMP.' }
  $items = @(Get-Item -LiteralPath $root) + @(Get-ChildItem -LiteralPath $root -Force -Recurse)
  if (@($items | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count) { throw 'Test directory contains a link.' }
  Remove-Item -LiteralPath $root -Recurse -Force
  if (Test-Path -LiteralPath $root) { throw 'Test directory was not removed.' }
}
