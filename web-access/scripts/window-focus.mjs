// Best-effort OS window raising for task handoff.
// Only runs on Windows outside WEB_ACCESS_TEST_MODE. Untrusted tab titles travel
// exclusively over UTF-8 stdin JSON (never interpolated into command text) and
// no other user window titles or URLs are ever written to stdout or logs.
import { spawn } from 'node:child_process';

const FOCUS_TIMEOUT_MS = 5000;
const MAX_OUTPUT_BYTES = 16384;
const MAX_TITLE_CHARS = 512;

const BROWSER_PROCESS_NAMES = new Map([
  ['edge', 'msedge'],
  ['chrome', 'chrome'],
  ['chrome-canary', 'chrome'],
  ['chromium', 'chromium'],
]);

const WINDOWS_FOCUS_SCRIPT = String.raw`
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$raw = [Console]::In.ReadToEnd()
if ([string]::IsNullOrWhiteSpace($raw)) {
  Write-Output '{"focused":false,"reason":"empty_request"}'
  exit 0
}
$req = $raw | ConvertFrom-Json

Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

public static class WebAccessWindowFocus {
  private const int AF_INET = 2;
  private const int TCP_TABLE_OWNER_PID_LISTENER = 3;
  private const uint ERROR_INSUFFICIENT_BUFFER = 122;
  private const uint LOOPBACK_IPV4 = 0x0100007Fu;
  private const int SW_RESTORE = 9;

  [StructLayout(LayoutKind.Sequential)]
  private struct MIB_TCPROW_OWNER_PID {
    public uint state;
    public uint localAddr;
    public uint localPort;
    public uint remoteAddr;
    public uint remotePort;
    public uint owningPid;
  }

  private sealed class CandidateWindow {
    public IntPtr Handle;
    public string NormalizedTitle;
  }

  private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

  [DllImport("iphlpapi.dll", SetLastError = true)]
  private static extern uint GetExtendedTcpTable(
    IntPtr pTcpTable, ref int pdwSize, bool bOrder, int ulAf, int tableClass, uint reserved);

  [DllImport("user32.dll")]
  private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

  [DllImport("user32.dll")]
  private static extern bool IsWindowVisible(IntPtr hWnd);

  [DllImport("user32.dll")]
  private static extern bool IsIconic(IntPtr hWnd);

  [DllImport("user32.dll")]
  private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);

  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  private static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int maxCount);

  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  private static extern int GetWindowTextLength(IntPtr hWnd);

  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  private static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int maxCount);

  [DllImport("user32.dll")]
  private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

  [DllImport("user32.dll")]
  private static extern bool BringWindowToTop(IntPtr hWnd);

  [DllImport("user32.dll")]
  private static extern bool SetForegroundWindow(IntPtr hWnd);

  [DllImport("user32.dll")]
  private static extern IntPtr GetForegroundWindow();

  [DllImport("user32.dll")]
  private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);

  [DllImport("kernel32.dll")]
  private static extern uint GetCurrentThreadId();

  private static string NormalizeTitle(string value) {
    if (string.IsNullOrEmpty(value)) return string.Empty;
    string cleaned = value.Replace("\u200b", "");
    return Regex.Replace(cleaned, @"\s+", " ").Trim();
  }

  private static uint FindTcpListenerPid(int targetPort) {
    if (targetPort <= 0 || targetPort > 65535) return 0;
    int bufferSize = 0;
    uint status = GetExtendedTcpTable(IntPtr.Zero, ref bufferSize, false, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0);
    if (status != ERROR_INSUFFICIENT_BUFFER || bufferSize <= 0) return 0;
    IntPtr buffer = Marshal.AllocHGlobal(bufferSize);
    try {
      status = GetExtendedTcpTable(buffer, ref bufferSize, false, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0);
      if (status != 0) return 0;
      int rowCount = Marshal.ReadInt32(buffer);
      int rowSize = Marshal.SizeOf(typeof(MIB_TCPROW_OWNER_PID));
      IntPtr rowPtr = IntPtr.Add(buffer, sizeof(int));
      for (int i = 0; i < rowCount; i++) {
        MIB_TCPROW_OWNER_PID row = (MIB_TCPROW_OWNER_PID)Marshal.PtrToStructure(rowPtr, typeof(MIB_TCPROW_OWNER_PID));
        int localPort = ((int)(row.localPort & 0xFF) << 8) | ((int)((row.localPort >> 8) & 0xFF));
        if (localPort == targetPort && (row.localAddr == LOOPBACK_IPV4 || row.localAddr == 0u)) {
          return row.owningPid;
        }
        rowPtr = IntPtr.Add(rowPtr, rowSize);
      }
      return 0;
    } finally {
      Marshal.FreeHGlobal(buffer);
    }
  }

  private static HashSet<uint> ResolveTargetPids(int cdpPort, string processName) {
    var pids = new HashSet<uint>();
    uint portPid = FindTcpListenerPid(cdpPort);
    if (portPid > 0) {
      if (string.IsNullOrEmpty(processName)) {
        pids.Add(portPid);
        return pids;
      }
      try {
        using (Process proc = Process.GetProcessById((int)portPid)) {
          if (string.Equals(proc.ProcessName, processName, StringComparison.OrdinalIgnoreCase)) {
            pids.Add(portPid);
            return pids;
          }
        }
      } catch {
        return pids;
      }
      return pids;
    }
    if (!string.IsNullOrEmpty(processName)) {
      try {
        foreach (Process proc in Process.GetProcessesByName(processName)) {
          try { pids.Add((uint)proc.Id); }
          finally { proc.Dispose(); }
        }
      } catch {}
    }
    return pids;
  }

  private static IntPtr SelectWindow(List<CandidateWindow> candidates, string rawTabTitle) {
    if (candidates.Count == 0) return IntPtr.Zero;
    if (candidates.Count == 1) return candidates[0].Handle;
    string title = NormalizeTitle(rawTabTitle);
    if (string.IsNullOrEmpty(title)) return IntPtr.Zero;

    IntPtr unique = MatchUnique(candidates, title, true);
    if (unique != IntPtr.Zero) return unique;
    unique = MatchUnique(candidates, title, false);
    if (unique != IntPtr.Zero) return unique;

    string stripped = title;
    if (stripped.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) stripped = stripped.Substring(8);
    else if (stripped.StartsWith("http://", StringComparison.OrdinalIgnoreCase)) stripped = stripped.Substring(7);
    if (!string.Equals(stripped, title, StringComparison.Ordinal) && stripped.Length > 0) {
      unique = MatchUnique(candidates, stripped, true);
      if (unique != IntPtr.Zero) return unique;
      unique = MatchUnique(candidates, stripped, false);
      if (unique != IntPtr.Zero) return unique;
    }
    return IntPtr.Zero;
  }

  private static IntPtr MatchUnique(List<CandidateWindow> candidates, string needle, bool prefixOnly) {
    IntPtr match = IntPtr.Zero;
    foreach (CandidateWindow candidate in candidates) {
      bool hit = prefixOnly
        ? candidate.NormalizedTitle.StartsWith(needle, StringComparison.Ordinal)
        : candidate.NormalizedTitle.IndexOf(needle, StringComparison.Ordinal) >= 0;
      if (!hit) continue;
      if (match != IntPtr.Zero) return IntPtr.Zero;
      match = candidate.Handle;
    }
    return match;
  }

  private static bool RaiseHandle(IntPtr hwnd) {
    if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
    BringWindowToTop(hwnd);
    SetForegroundWindow(hwnd);
    if (GetForegroundWindow() == hwnd) return true;

    IntPtr fg = GetForegroundWindow();
    uint fgPid;
    uint fgThread = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out fgPid) : 0;
    uint targetPid;
    uint targetThread = GetWindowThreadProcessId(hwnd, out targetPid);
    uint currentThread = GetCurrentThreadId();
    bool attachedFg = false;
    bool attachedTarget = false;
    try {
      if (fgThread != 0 && fgThread != currentThread) {
        attachedFg = AttachThreadInput(currentThread, fgThread, true);
      }
      if (targetThread != 0 && targetThread != currentThread && targetThread != fgThread) {
        attachedTarget = AttachThreadInput(currentThread, targetThread, true);
      }
      if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
      BringWindowToTop(hwnd);
      SetForegroundWindow(hwnd);
    } finally {
      if (attachedTarget) AttachThreadInput(currentThread, targetThread, false);
      if (attachedFg) AttachThreadInput(currentThread, fgThread, false);
    }
    return GetForegroundWindow() == hwnd;
  }

  public static string Focus(int cdpPort, string processName, string tabTitle) {
    HashSet<uint> allowedPids = ResolveTargetPids(cdpPort, processName);
    if (allowedPids.Count == 0) return "{\"focused\":false,\"reason\":\"no_browser_window\"}";

    var candidates = new List<CandidateWindow>();
    EnumWindows((hwnd, lp) => {
      uint pid;
      GetWindowThreadProcessId(hwnd, out pid);
      if (!allowedPids.Contains(pid)) return true;
      if (!IsWindowVisible(hwnd) && !IsIconic(hwnd)) return true;
      var cls = new StringBuilder(64);
      GetClassName(hwnd, cls, cls.Capacity);
      if (!string.Equals(cls.ToString(), "Chrome_WidgetWin_1", StringComparison.Ordinal)) return true;
      int length = GetWindowTextLength(hwnd);
      if (length <= 0) return true;
      var title = new StringBuilder(length + 1);
      GetWindowText(hwnd, title, title.Capacity);
      string normalized = NormalizeTitle(title.ToString());
      if (normalized.Length == 0) return true;
      candidates.Add(new CandidateWindow { Handle = hwnd, NormalizedTitle = normalized });
      return true;
    }, IntPtr.Zero);

    if (candidates.Count == 0) return "{\"focused\":false,\"reason\":\"no_browser_window\"}";
    IntPtr target = SelectWindow(candidates, tabTitle);
    if (target == IntPtr.Zero) return "{\"focused\":false,\"reason\":\"ambiguous_window\"}";

    bool focused = RaiseHandle(target);
    return focused
      ? "{\"focused\":true,\"reason\":\"focused\"}"
      : "{\"focused\":false,\"reason\":\"foreground_refused\"}";
  }
}
'@

$port = if ($null -ne $req.cdpPort) { [int]$req.cdpPort } else { 0 }
$proc = if ($null -ne $req.processName) { [string]$req.processName } else { '' }
$title = if ($null -ne $req.tabTitle) { [string]$req.tabTitle } else { '' }
Write-Output ([WebAccessWindowFocus]::Focus($port, $proc, $title))
`;

const ENCODED_WINDOWS_FOCUS_SCRIPT = Buffer.from(WINDOWS_FOCUS_SCRIPT, 'utf16le').toString('base64');

export function browserProcessName(browserId) {
  return BROWSER_PROCESS_NAMES.get(String(browserId || '').toLowerCase()) || null;
}

export function sanitizeTabTitle(tabTitle) {
  return String(tabTitle || '')
    .replace(/[\x00-\x1f\x7f\u200b]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, MAX_TITLE_CHARS);
}

export async function focusBrowserWindow({
  browserId = null,
  cdpPort = null,
  tabTitle = '',
  timeoutMs = FOCUS_TIMEOUT_MS,
} = {}) {
  if (process.platform !== 'win32') {
    return { attempted: false, focused: null, reason: 'unsupported_platform' };
  }
  if (process.env.WEB_ACCESS_TEST_MODE === '1') {
    return { attempted: false, focused: null, reason: 'test_mode' };
  }
  const normalizedPort = Number.isInteger(cdpPort) && cdpPort >= 1 && cdpPort <= 65535 ? cdpPort : 0;
  const processName = browserProcessName(browserId);
  if (!normalizedPort && !processName) {
    return { attempted: false, focused: false, reason: 'browser_unidentified' };
  }
  const request = JSON.stringify({
    cdpPort: normalizedPort,
    processName,
    tabTitle: sanitizeTabTitle(tabTitle),
  });
  const boundedTimeout = Math.max(250, Math.min(10000, Number(timeoutMs) || FOCUS_TIMEOUT_MS));

  const output = await new Promise((resolve) => {
    let child;
    try {
      child = spawn(
        'powershell.exe',
        ['-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden', '-EncodedCommand', ENCODED_WINDOWS_FOCUS_SCRIPT],
        { windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'] },
      );
    } catch {
      resolve(null);
      return;
    }
    const chunks = [];
    let size = 0;
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve(value);
    };
    const timer = setTimeout(() => {
      try { child.kill(); } catch {}
      finish(null);
    }, boundedTimeout);
    child.stdout.on('data', (chunk) => {
      size += chunk.length;
      if (size > MAX_OUTPUT_BYTES) {
        try { child.kill(); } catch {}
        finish(null);
        return;
      }
      chunks.push(chunk);
    });
    child.on('error', () => finish(null));
    child.on('close', (code) => {
      const buffer = Buffer.concat(chunks);
      chunks.length = 0;
      finish(code === 0 && size <= MAX_OUTPUT_BYTES ? buffer.toString('utf8') : null);
    });
    child.stdin.on('error', () => {});
    child.stdin.end(request, 'utf8');
  });

  if (!output) return { attempted: true, focused: false, reason: 'helper_failed' };
  try {
    const line = output.trim().split(/\r?\n/).pop();
    const parsed = JSON.parse(line);
    return {
      attempted: true,
      focused: Boolean(parsed?.focused),
      reason: typeof parsed?.reason === 'string' ? parsed.reason : 'unknown',
    };
  } catch {
    return { attempted: true, focused: false, reason: 'invalid_response' };
  }
}
