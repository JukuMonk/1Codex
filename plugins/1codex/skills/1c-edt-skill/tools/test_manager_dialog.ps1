param([int]$ManagerId, [string]$ExpectedFile)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$manager = Get-Process -Id $ManagerId -ErrorAction SilentlyContinue
if (!$manager) { exit 0 }
$ui = [Windows.Automation.AutomationElement]
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class ManagerWindows {
    [StructLayout(LayoutKind.Sequential)] private struct Point { public int x, y; }
    [DllImport("user32.dll")] private static extern bool ScreenToClient(IntPtr window, ref Point point);
    [DllImport("user32.dll")] private static extern IntPtr ChildWindowFromPointEx(IntPtr window, Point point, uint flags);
    [DllImport("user32.dll")] private static extern bool PostMessage(IntPtr window, uint message, IntPtr key, IntPtr point);
    [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    public static bool PressInModal(IntPtr window, uint pid, int x, int y) {
        Point local = new Point();
        for (int depth = 0; depth < 32; depth++) {
            uint owner;
            GetWindowThreadProcessId(window, out owner);
            if (owner != pid) return false;
            local = new Point { x=x, y=y };
            if (!ScreenToClient(window, ref local)) return false;
            IntPtr child = ChildWindowFromPointEx(window, local, 7);
            if (child == IntPtr.Zero || child == window) {
                var location = new IntPtr((local.x & 65535) | ((local.y & 65535) << 16));
                return PostMessage(window, 0x0201, new IntPtr(1), location) &&
                       PostMessage(window, 0x0202, IntPtr.Zero, location);
            }
            window = child;
        }
        return false;
    }
    private delegate bool Callback(IntPtr window, IntPtr state);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Callback callback, IntPtr state);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder name, int capacity);
    public static List<IntPtr> ForProcess(uint pid) {
        var found = new List<IntPtr>();
        EnumWindows((window, unused) => {
            uint owner;
            GetWindowThreadProcessId(window, out owner);
            if (owner == pid && IsWindowVisible(window)) {
                var name = new StringBuilder(128);
                GetClassName(window, name, name.Capacity);
                if (name.ToString().StartsWith("V8TopLevelFrame") && name.ToString().EndsWith("sec")) found.Add(window);
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }
}
'@
$trees = [Windows.Automation.TreeScope]
$always = [Windows.Automation.Condition]::TrueCondition
[void][ManagerWindows]::SetThreadDpiAwarenessContext([IntPtr](-4))
$pending = [IntPtr]::Zero
$timer = [Diagnostics.Stopwatch]::new()
$pressed = $false
while (!$manager.HasExited) {
    $handles = [ManagerWindows]::ForProcess($ManagerId)
    if ($pending -ne [IntPtr]::Zero -and !$handles.Contains($pending)) {
        Write-Output 'confirmed-exact-epf'
        $pending = [IntPtr]::Zero
    }
    foreach ($handle in $handles) {
        try {
            # Use the actual modal HWND. The root provider can omit 1C text until refreshed.
            $modal = $ui::FromHandle($handle)
            if ($modal.Current.ProcessId -ne $ManagerId) { continue }
            $nodes = $modal.FindAll($trees::Descendants, $always)
            $buttons = @()
            $deny = @()
            $notice = @()
            foreach ($node in $nodes) {
                $name = $node.Current.Name.Trim()
                if ($node.Current.ControlType -eq [Windows.Automation.ControlType]::Text -and
                    $name -match '^(Предупреждение безопасности|Security warning)(\s|$)') { $notice += $name }
                if ($node.Current.ControlType -eq [Windows.Automation.ControlType]::Button) {
                    if ($name -in @('Да','Yes')) { $buttons += $node }
                    if ($name -in @('Нет','No')) { $deny += $node }
                }
            }
            if (!$notice.Count) { continue }
            $lines = @($notice[0] -split '\r?\n' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
            $ru = $lines.Count -ge 3 -and $lines[0] -eq 'Предупреждение безопасности' -and
                $lines[1] -match '^Открывается "[^"]+" из файла "(?<epf>[^"]+)"\.$' -and
                $lines[-1] -eq 'Разрешить открывать данный файл?'
            $en = $false
            if (!$ru -and $lines.Count -ge 3 -and $lines[0] -eq 'Security warning') {
                $en = $lines[1] -match '^Opening "[^"]+" from file "(?<epf>[^"]+)"\.$' -and
                    $lines[-1] -eq 'Allow opening this file?'
            }
            if ((!$ru -and !$en) -or $notice.Count -ne 1 -or $buttons.Count -ne 1 -or $deny.Count -ne 1 -or
                !$ExpectedFile -or ![string]::Equals($Matches.epf,$ExpectedFile,[StringComparison]::OrdinalIgnoreCase)) {
                Write-Output 'unrecognized-security-dialog'
                exit 3
            }
            if ($buttons[0].Current.ProcessId -ne $ManagerId -or !$buttons[0].Current.IsEnabled) { continue }
            if ($pending -ne $handle) {
                $pending = $handle
                $timer.Restart()
                $pressed = $false
                $buttons[0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
            } elseif ($timer.Elapsed.TotalSeconds -gt 8) {
                Write-Output 'confirmation-did-not-close-dialog'
                exit 3
            } elseif (!$pressed -and $timer.Elapsed.TotalSeconds -gt 1) {
                # Some 1C builds acknowledge Invoke without activating the button.
                # Use its current accessibility bounds inside this specific owned modal.
                $rect = $buttons[0].Current.BoundingRectangle
                if ($rect.IsEmpty -or $rect.Width -le 0 -or $rect.Height -le 0 -or
                    !$modal.Current.BoundingRectangle.Contains($rect)) { exit 3 }
                $pressed = [ManagerWindows]::PressInModal($handle,$ManagerId,
                    [int]($rect.X+$rect.Width/2),[int]($rect.Y+$rect.Height/2))
            }
        } catch [Windows.Automation.ElementNotAvailableException] {
            continue
        }
    }
    Start-Sleep -Milliseconds 250
}
