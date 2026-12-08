param(
    [ValidateSet('Baseline', 'Precheck', 'Apply', 'Rollback')]
    [string]$Mode = 'Baseline',
    [string]$BaselinePath = '',
    [ValidateSet('all', 'power', 'repair-task')]
    [string]$Change = 'all',
    [string]$ApprovedBy = '',
    [string]$ApprovalRef = '',
    [string]$RepairTaskName = 'OrbitApp-WinBox-Repair',
    [int]$RepairTaskPeriodSeconds = 300,
    [string]$RepoRoot = 'D:\butler\butler-panel',
    [string]$PythonExe = '',
    [string]$RepairLogPath = 'D:\agent\logs\winbox-host-repair.log'
)

# WinBox host-change authorization package.
# Baseline and Precheck only read. Apply and Rollback need an owner approval
# reference plus a baseline captured on this host first.
# The repair task runs the merged entry point sync/agent_appliance.py --repair-winbox,
# so the periodic recovery logic stays in exactly one place.

$ErrorActionPreference = 'Stop'
$script:Actions = [Collections.Generic.List[string]]::new()
$script:TargetHost = 'example-org'
$script:DisplayAdapter = 'SudoMaker Virtual Display Adapter'
$script:DisplayInstance = 'ROOT\DISPLAY\0001'
$script:ServiceName = 'ApolloService'

if (-not $BaselinePath) {
    $BaselinePath = Join-Path $env:LOCALAPPDATA 'OrbitApp\winbox-host-baseline.json'
}

function Assert-WinBoxHost {
    if ($env:COMPUTERNAME -ne $script:TargetHost) {
        throw "Host $($env:COMPUTERNAME) is not the authorized WinBox host ($script:TargetHost)."
    }
}

function Read-ACIndex($group, $setting) {
    $lines = powercfg /query SCHEME_CURRENT $group $setting
    if ($LASTEXITCODE -ne 0) { throw "powercfg query $setting failed ($LASTEXITCODE)" }
    # The last two indices are AC and DC in both Chinese and English.
    $values = [regex]::Matches(($lines -join ' '), '0x[0-9a-fA-F]{8}\b')
    if ($values.Count -lt 2) { throw "Missing AC/DC indices for $setting" }
    return $values[$values.Count - 2].Value.ToLowerInvariant()
}

function Read-Display {
    $devices = @(Get-CimInstance Win32_PnPEntity -Filter "Name='$script:DisplayAdapter' AND PNPClass='Display'")
    $device = $null
    if ($devices.Count -eq 1 -and $devices[0].DeviceID -eq $script:DisplayInstance) { $device = $devices[0] }
    $video = Get-CimInstance Win32_VideoController -Filter "Name='$script:DisplayAdapter'" | Where-Object PNPDeviceID -eq $script:DisplayInstance
    $service = Get-CimInstance Win32_Service -Filter "Name='$script:ServiceName'"
    $ready = $device -and $device.Present -and $null -ne $device.ConfigManagerErrorCode -and
        $device.ConfigManagerErrorCode -eq 0 -and $video.CurrentHorizontalResolution -gt 0 -and $video.CurrentVerticalResolution -gt 0
    return [ordered]@{
        service = $service.State
        instance = $device.DeviceID
        code = $device.ConfigManagerErrorCode
        present = [bool]$device.Present
        width = $video.CurrentHorizontalResolution
        height = $video.CurrentVerticalResolution
        ok = [bool]($ready -and $service.State -eq 'Running')
    }
}

function ConvertTo-Seconds([string]$value) {
    # Scheduled task repetition intervals come back as ISO 8601 durations ("PT5M"),
    # which TimeSpan.Parse does not understand.
    if (-not $value) { return 0 }
    try { return [int]([System.Xml.XmlConvert]::ToTimeSpan($value)).TotalSeconds } catch { }
    return [int]([TimeSpan]::Parse($value)).TotalSeconds
}

function Read-RepairTask($name) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $task) {
        return [ordered]@{
            name = $name; exists = $false; state = 'Missing'; enabled = $false
            period_seconds = 0; last_run = $null; last_result = $null
        }
    }
    $period = 0
    foreach ($trigger in @($task.Triggers)) {
        if ($trigger.Repetition -and $trigger.Repetition.Interval) {
            $period = ConvertTo-Seconds $trigger.Repetition.Interval
        }
    }
    $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
    $lastRun = $null
    $lastResult = $null
    if ($info) {
        if ($info.LastRunTime) { $lastRun = $info.LastRunTime.ToUniversalTime().ToString('o') }
        $lastResult = $info.LastTaskResult
    }
    return [ordered]@{
        name = $name; exists = $true; state = [string]$task.State; enabled = [bool]$task.Settings.Enabled
        period_seconds = $period; last_run = $lastRun; last_result = $lastResult
    }
}

function Read-State {
    return [ordered]@{
        host = $env:COMPUTERNAME
        captured_at = (Get-Date).ToUniversalTime().ToString('o')
        ac_standby_hex = Read-ACIndex SUB_SLEEP STANDBYIDLE
        ac_hibernate_hex = Read-ACIndex SUB_SLEEP HIBERNATEIDLE
        ac_video_hex = Read-ACIndex SUB_VIDEO VIDEOIDLE
        repair_task = Read-RepairTask $RepairTaskName
        virtual_display = Read-Display
    }
}

function HexToSeconds([string]$hex) {
    return [Convert]::ToInt64($hex.Substring(2), 16)
}

function Save-Baseline($state) {
    $dir = Split-Path -Parent $BaselinePath
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    $json = $state | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText($BaselinePath, $json, (New-Object Text.UTF8Encoding($false)))
}

function Load-Baseline {
    if (-not (Test-Path $BaselinePath)) { throw "No baseline at $BaselinePath. Run -Mode Baseline first." }
    return (Get-Content $BaselinePath -Raw | ConvertFrom-Json)
}

function Set-PowerAc([string]$setting, [int]$minutes) {
    $null = powercfg /change $setting $minutes
    if ($LASTEXITCODE -ne 0) { throw "powercfg change $setting $minutes failed ($LASTEXITCODE)" }
    $script:Actions.Add("powercfg /change $setting $minutes")
}

function Get-PythonExe {
    if ($PythonExe) { return $PythonExe }
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "python.exe not found. Pass -PythonExe." }
    return $cmd.Source
}

function Register-RepairTask {
    $python = Get-PythonExe
    $script = Join-Path $RepoRoot 'sync\agent_appliance.py'
    if (-not (Test-Path $script)) { throw "Merged entry point not found at $script" }
    $logDir = Split-Path -Parent $RepairLogPath
    if ($logDir -and -not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $arguments = '/c ""{0}" "{1}" --repair-winbox >> "{2}" 2>&1"' -f $python, $script, $RepairLogPath
    $action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument $arguments -WorkingDirectory $RepoRoot
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Seconds $RepairTaskPeriodSeconds)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -StartWhenAvailable
    $principal = New-ScheduledTaskPrincipal -UserId 'DEVUSER' -LogonType S4U -RunLevel Highest
    $description = 'OrbitApp WinBox host self-heal: runs the merged sync/agent_appliance.py --repair-winbox every {0} seconds.' -f $RepairTaskPeriodSeconds
    $null = Register-ScheduledTask -TaskName $RepairTaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Description $description -Force
    $script:Actions.Add("Register-ScheduledTask $RepairTaskName (period $RepairTaskPeriodSeconds s)")
}

function Unregister-RepairTask {
    $null = Unregister-ScheduledTask -TaskName $RepairTaskName -Confirm:$false
    $script:Actions.Add("Unregister-ScheduledTask $RepairTaskName")
}

function Disable-RepairTask {
    $null = Disable-ScheduledTask -TaskName $RepairTaskName
    $script:Actions.Add("Disable-ScheduledTask $RepairTaskName")
}

function Enable-RepairTask {
    $null = Enable-ScheduledTask -TaskName $RepairTaskName
    $script:Actions.Add("Enable-ScheduledTask $RepairTaskName")
}

function Compare-State($base, $live) {
    $items = [Collections.Generic.List[object]]::new()
    foreach ($key in @('ac_standby_hex', 'ac_hibernate_hex', 'ac_video_hex')) {
        $status = 'OK'
        if ([string]$base.$key -ne [string]$live.$key) { $status = 'DRIFT' }
        $items.Add([ordered]@{ item = $key; status = $status; baseline = $base.$key; live = $live.$key })
    }
    $baseTask = $base.repair_task
    $liveTask = $live.repair_task
    $taskStatus = 'OK'
    if ([bool]$baseTask.exists -ne [bool]$liveTask.exists) {
        $taskStatus = if ([bool]$liveTask.exists) { 'EXTRA' } else { 'MISSING' }
    } elseif ([bool]$liveTask.exists) {
        if ([bool]$baseTask.enabled -ne [bool]$liveTask.enabled) { $taskStatus = 'DRIFT' }
        elseif ([int]$baseTask.period_seconds -ne [int]$liveTask.period_seconds) { $taskStatus = 'DRIFT' }
    }
    $items.Add([ordered]@{
        item = 'repair_task'; status = $taskStatus
        baseline = "$($baseTask.state)/enabled=$($baseTask.enabled)/period=$($baseTask.period_seconds)"
        live = "$($liveTask.state)/enabled=$($liveTask.enabled)/period=$($liveTask.period_seconds)"
    })
    $displayStatus = 'OK'
    if ($base.virtual_display.service -ne $live.virtual_display.service) { $displayStatus = 'DRIFT' }
    elseif ($base.virtual_display.instance -ne $live.virtual_display.instance) { $displayStatus = 'DRIFT' }
    elseif ([int]$base.virtual_display.code -ne [int]$live.virtual_display.code) { $displayStatus = 'DRIFT' }
    elseif ([bool]$base.virtual_display.ok -ne [bool]$live.virtual_display.ok) { $displayStatus = 'DRIFT' }
    $items.Add([ordered]@{
        item = 'virtual_display'; status = $displayStatus
        baseline = "service=$($base.virtual_display.service)/instance=$($base.virtual_display.instance)/code=$($base.virtual_display.code)/ok=$($base.virtual_display.ok)"
        live = "service=$($live.virtual_display.service)/instance=$($live.virtual_display.instance)/code=$($live.virtual_display.code)/ok=$($live.virtual_display.ok)"
    })
    return $items
}

$exit = 0
try {
    if ($Mode -eq 'Baseline') {
        $state = Read-State
        Save-Baseline $state
        Write-Host "Baseline captured at $BaselinePath"
        $state | ConvertTo-Json -Depth 5 -Compress
        exit 0
    }

    if ($Mode -eq 'Precheck') {
        $base = Load-Baseline
        $live = Read-State
        $items = Compare-State $base $live
        $drift = @($items | Where-Object { $_.status -ne 'OK' })
        foreach ($item in $items) { Write-Host "$($item.status) $($item.item): baseline=$($item.baseline) live=$($item.live)" }
        if ($drift.Count -gt 0) {
            Write-Host "Precheck found $($drift.Count) difference(s) against the baseline."
            $exit = 1
        } else {
            Write-Host "Precheck found no difference against the baseline."
        }
        [ordered]@{ mode = 'Precheck'; ok = ($drift.Count -eq 0); items = $items; live = $live } | ConvertTo-Json -Depth 5 -Compress
        exit $exit
    }

    if ($Mode -eq 'Apply') {
        Assert-WinBoxHost
        if (-not $ApprovedBy -or -not $ApprovalRef) {
            throw "Apply needs -ApprovedBy and -ApprovalRef (owner confirmation, see TON-2810)."
        }
        $base = Load-Baseline
        $before = Read-State
        if ($Change -in @('all', 'power')) {
            $map = [ordered]@{
                ac_video_hex = 'monitor-timeout-ac'
                ac_standby_hex = 'standby-timeout-ac'
                ac_hibernate_hex = 'hibernate-timeout-ac'
            }
            foreach ($key in $map.Keys) {
                if ([string]$before.$key -eq '0x00000000') { continue }
                Set-PowerAc $map[$key] 0
            }
        }
        if ($Change -in @('all', 'repair-task')) {
            $task = $before.repair_task
            $needs = -not [bool]$task.exists
            if (-not $needs) {
                if (-not [bool]$task.enabled) { $needs = $true }
                if ([int]$task.period_seconds -ne $RepairTaskPeriodSeconds) { $needs = $true }
            }
            if ($needs) { Register-RepairTask } else { Write-Host "Repair task already matches the requested period and state." }
        }
        $after = Read-State
        # Verify only the items this change scope owns.
        $powerOk = $true
        if ($Change -in @('all', 'power')) {
            $powerOk = ($after.ac_video_hex -eq '0x00000000' -and $after.ac_standby_hex -eq '0x00000000' -and
                $after.ac_hibernate_hex -eq '0x00000000')
        }
        $taskOk = $true
        if ($Change -in @('all', 'repair-task')) {
            $taskOk = ([bool]$after.repair_task.exists -and [bool]$after.repair_task.enabled -and
                [int]$after.repair_task.period_seconds -eq $RepairTaskPeriodSeconds)
        }
        $ok = ($powerOk -and $taskOk)
        if (-not $ok) { $exit = 1 }
        Write-Host "Applied by $ApprovedBy ($ApprovalRef)."
        [ordered]@{ mode = 'Apply'; ok = $ok; power_ok = $powerOk; task_ok = $taskOk; display_ok = [bool]$after.virtual_display.ok; actions = $script:Actions.ToArray(); before = $before; after = $after } | ConvertTo-Json -Depth 5 -Compress
        exit $exit
    }

    if ($Mode -eq 'Rollback') {
        Assert-WinBoxHost
        if (-not $ApprovedBy -or -not $ApprovalRef) {
            throw "Rollback needs -ApprovedBy and -ApprovalRef (owner confirmation, see TON-2810)."
        }
        $base = Load-Baseline
        $before = Read-State
        if ($Change -in @('all', 'power')) {
            $map = [ordered]@{
                ac_video_hex = 'monitor-timeout-ac'
                ac_standby_hex = 'standby-timeout-ac'
                ac_hibernate_hex = 'hibernate-timeout-ac'
            }
            foreach ($key in $map.Keys) {
                $baselineHex = [string]$base.$key
                if ($baselineHex -eq '0x00000000') { continue }
                $seconds = HexToSeconds $baselineHex
                $minutes = [int][math]::Round($seconds / 60)
                if ($seconds % 60 -ne 0) {
                    Write-Host "Baseline $key is $seconds seconds, not a whole minute. Restoring $minutes minute(s); an exact restore is not possible."
                }
                Set-PowerAc $map[$key] $minutes
            }
        }
        if ($Change -in @('all', 'repair-task')) {
            $baseTask = $base.repair_task
            $liveTask = $before.repair_task
            if ([bool]$liveTask.exists) {
                if (-not [bool]$baseTask.exists) {
                    Unregister-RepairTask
                } elseif ([bool]$baseTask.enabled -ne [bool]$liveTask.enabled) {
                    if ([bool]$baseTask.enabled) { Enable-RepairTask } else { Disable-RepairTask }
                } elseif ([int]$baseTask.period_seconds -ne [int]$liveTask.period_seconds) {
                    Register-RepairTask
                }
            }
        }
        $after = Read-State
        $items = Compare-State $base $after
        $drift = @($items | Where-Object { $_.status -ne 'OK' })
        $ok = ($drift.Count -eq 0)
        if (-not $ok) { $exit = 1 }
        Write-Host "Rolled back by $ApprovedBy ($ApprovalRef)."
        [ordered]@{ mode = 'Rollback'; ok = $ok; actions = $script:Actions.ToArray(); before = $before; after = $after; drift = $items } | ConvertTo-Json -Depth 5 -Compress
        exit $exit
    }

    throw "Unknown mode $Mode"
} catch {
    Write-Host "ERROR: $($_.Exception.Message)"
    [ordered]@{ mode = $Mode; ok = $false; error = $_.Exception.Message; actions = $script:Actions.ToArray() } | ConvertTo-Json -Depth 5 -Compress
    exit 2
}
