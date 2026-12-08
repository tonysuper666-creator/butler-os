# Invoked by agent_appliance.py on the Windows host, locally or via Studio.
$ErrorActionPreference = 'Stop'
$now = Get-Date
$cutoff = $now.AddHours(-24)
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$sid = $identity.User.Value
$snapshot = @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,Name,CreationDate,ExecutablePath,CommandLine)
$byId = @{}
foreach ($row in $snapshot) { $byId[[int]$row.ProcessId] = $row }
$killed = @()
$removed = @()
$errors = @()

foreach ($row in $snapshot) {
    if (!$row.CreationDate -or $row.CreationDate -ge $now.AddHours(-1)) { continue }
    if (!$row.ExecutablePath -or !$row.CommandLine -or $row.CommandLine -match $protectedPattern) { continue }
    # Never use an argument mentioning a browser as evidence of executable identity.
    $automation = $row.Name -in @('chrome.exe', 'headless_shell.exe', 'chrome-headless-shell.exe', 'chromium.exe', 'firefox.exe') -and
        $row.ExecutablePath -match '\\(ms-playwright|puppeteer|chrome-for-testing)\\' -and
        $row.CommandLine -match '(?:^|\s)--?headless(?:=|\s|$)'
    if (!$automation -and $row.Name -ne 'agent-browser.exe') { continue }
    $parent = $byId[[int]$row.ParentProcessId]
    if ($parent -and (!$parent.CreationDate -or $parent.CreationDate -le $row.CreationDate)) { continue }
    $process = Get-Process -Id $row.ProcessId -ErrorAction SilentlyContinue
    if (!$process) { continue }
    try {
        # Pin the kernel process object before checking the CIM identity again.
        $null = $process.Handle
        $live = Get-CimInstance Win32_Process -Filter "ProcessId=$($row.ProcessId)"
        if (!$live -or $live.CreationDate -ne $row.CreationDate -or $live.ExecutablePath -ne $row.ExecutablePath) { continue }
        $owner = Invoke-CimMethod -InputObject $live -MethodName GetOwnerSid
        if ($owner.ReturnValue -ne 0 -or $owner.Sid -ne $sid) { continue }
        $process.Kill()
        if (!$process.WaitForExit(5000)) { throw 'process still running' }
        $killed += [ordered]@{pid=$row.ProcessId; age_sec=[int]($now - $row.CreationDate).TotalSeconds}
    } catch {
        if (!$process.HasExited) { $errors += "process $($row.ProcessId): $($_.Exception.GetType().Name)" }
    } finally { $process.Dispose() }
}

# Only direct, stale UIA directories under this identity's temp root. Walk one
# level at a time so a nested junction can never lead cleanup into another tree.
$root = Get-Item -LiteralPath $env:TEMP
$reparse = [IO.FileAttributes]::ReparsePoint
if (!$root.PSIsContainer -or ($root.Attributes -band $reparse)) { throw 'Unexpected TEMP root' }
$privateTemp = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Temp'
$privateRoot = $root.FullName -eq $privateTemp -or $root.FullName.StartsWith($privateTemp + '\', [StringComparison]::OrdinalIgnoreCase)
foreach ($dir in Get-ChildItem -LiteralPath $root.FullName -Directory -Filter 'butler-uia-*' -Force) {
    if ($dir.Parent.FullName -ne $root.FullName -or $dir.LastWriteTime -ge $cutoff -or ($dir.Attributes -band $reparse)) { continue }
    if ($snapshot | Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($dir.FullName, [StringComparison]::OrdinalIgnoreCase) -ge 0 } | Select-Object -First 1) { continue }
    try {
        $owner = (Get-Acl -LiteralPath $dir.FullName).GetOwner([Security.Principal.SecurityIdentifier]).Value
        # Elevated tokens can create files with their default group as owner.
        if ($owner -ne $sid -and !($privateRoot -and $owner -eq $identity.Owner.Value)) { continue }
        $items = [Collections.Generic.List[IO.FileSystemInfo]]::new()
        $items.Add($dir)
        $safe = $true
        for ($i = 0; $safe -and $i -lt $items.Count; $i++) {
            $item = $items[$i]
            if ($item -is [IO.DirectoryInfo]) {
                foreach ($child in $item.EnumerateFileSystemInfos()) {
                    if (($child.Attributes -band $reparse) -or $child.LastWriteTime -ge $cutoff) { $safe = $false; break }
                    $items.Add($child)
                }
            }
        }
        if (!$safe) { continue }
        # Non-recursive deletes fail if new contents appeared during the scan.
        for ($i = $items.Count - 1; $i -ge 0; $i--) { $items[$i].Delete() }
        $removed += $dir.Name
    } catch { $errors += "directory $($dir.Name): $($_.Exception.GetType().Name)" }
}
[ordered]@{ok=($errors.Count -eq 0); scanned_processes=$snapshot.Count; reaped_pids=$killed; reaped_dirs=$removed; errors=$errors} | ConvertTo-Json -Compress -Depth 4
