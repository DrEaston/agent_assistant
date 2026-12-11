# Run this yourself on the laptop, once a year (Studio #112). It makes Claude Code's one-year sign-in for
# background jobs and saves it in Windows Credential Manager as DieterClaudeToken, so Dieter's usage refresh can
# use it. Nothing is printed, logged or sent anywhere.
#
#   powershell -ExecutionPolicy Bypass -File scripts\save_claude_token.ps1
#
# Builds must never run this: the sign-in waits for you in the browser and a build ends before it finishes.

$ErrorActionPreference = "Stop"
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) { throw "Claude Code isn't installed on this PC." }

Write-Host "Step 1: a Claude sign-in page opens in your browser. Approve it."
Write-Host "        When it's done, this window shows a long token starting with sk-ant-oat. Copy it (select it, then Enter or Ctrl+C)."
& claude setup-token

Write-Host ""
Write-Host "Step 2: paste that token here. It stays hidden."
$secret = Read-Host "Claude token (hidden)" -AsSecureString
$blob = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try { $plain = ([Runtime.InteropServices.Marshal]::PtrToStringBSTR($blob)).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($blob) }
if (-not $plain.StartsWith("sk-ant-")) { Remove-Variable plain; throw "That doesn't look like a Claude token. Nothing was saved; run this again." }
# Save through Windows' credential API directly, so the token never appears on a command line (cmdkey would put it
# in the process arguments, which other programs on this PC can read while it runs).
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class DieterCred {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  struct CREDENTIAL {
    public int Flags; public int Type; public string TargetName; public string Comment;
    public System.Runtime.InteropServices.ComTypes.FILETIME LastWritten;
    public int CredentialBlobSize; public IntPtr CredentialBlob; public int Persist;
    public int AttributeCount; public IntPtr Attributes; public string TargetAlias; public string UserName;
  }
  [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
  static extern bool CredWriteW(ref CREDENTIAL cred, int flags);
  public static int Save(string target, string user, string secret) {
    byte[] bytes = System.Text.Encoding.Unicode.GetBytes(secret);
    IntPtr blob = Marshal.AllocHGlobal(bytes.Length);
    try {
      Marshal.Copy(bytes, 0, blob, bytes.Length);
      CREDENTIAL c = new CREDENTIAL();
      c.Type = 1; c.TargetName = target; c.UserName = user; c.Persist = 2;
      c.CredentialBlob = blob; c.CredentialBlobSize = bytes.Length;
      if (CredWriteW(ref c, 0)) return 0;
      return Marshal.GetLastWin32Error();
    } finally {
      for (int i = 0; i < bytes.Length; i++) { Marshal.WriteByte(blob, i, 0); }
      Marshal.FreeHGlobal(blob);
      Array.Clear(bytes, 0, bytes.Length);
    }
  }
}
"@
$code = [DieterCred]::Save("DieterClaudeToken", "dieter", $plain)
Remove-Variable plain
if ($code -ne 0) { throw "Windows didn't save the token (error $code). Nothing was saved; run this again." }
Write-Host "Saved. Dieter's background Claude usage refresh can use it now. Close this window."
