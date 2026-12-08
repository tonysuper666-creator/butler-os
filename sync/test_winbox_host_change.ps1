# Fixture test for sync/winbox_host_change.ps1.
# Every OS command the package touches (powercfg, scheduled tasks, CIM display
# queries) is replaced by an in-memory stub, so the suite never writes a power
# setting, a scheduled task, or a device on the host it runs on.
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'winbox_host_change.ps1'
$repoRoot = Split-Path -Parent $PSScriptRoot
$baselineFile = Join-Path $env:TEMP ("orbitapp-host-change-fixture-{0}.json" -f $PID)
$taskName = 'OrbitApp-WinBox-Repair'

$ac = @{STANDBYIDLE=0; HIBERNATEIDLE=0; VIDEOIDLE=600}
$mapping = @{'monitor-timeout-ac'='VIDEOIDLE'; 'standby-timeout-ac'='STANDBYIDLE'; 'hibernate-timeout-ac'='HIBERNATEIDLE'}
$writes = [Collections.Generic.List[string]]::new()
$fixtureTask = @{exists=$false; enabled=$false; period=0; state='Missing'}
$realHost = $env:COMPUTERNAME

function powercfg {
    [CmdletBinding()]
    param($op, $arg1, $arg2, $arg3)
    $global:LASTEXITCODE = 0
    if ($op -eq '/query') {
        if (-not $ac.ContainsKey($arg3)) { throw "unexpected power query $arg3" }
        return ('AC: 0x{0:x8} DC: 0x000000b4' -f $ac[$arg3])
    }
    if ($op -ne '/change') { throw 'unexpected power verb' }
    if (-not $mapping.ContainsKey($arg1)) { throw "unexpected power setting $arg1" }
    $writes.Add("powercfg /change $arg1 $arg2")
    $ac[$mapping[$arg1]] = [int]$arg2 * 60
}

function Get-CimInstance {
    [CmdletBinding()]
    param($ClassName, $Filter)
    switch ($ClassName) {
        'Win32_Service' { return [pscustomobject]@{ Name='ApolloService'; State='Running'; StartMode='Auto' } }
        'Win32_PnPEntity' { return [pscustomobject]@{ DeviceID='ROOT\DISPLAY\0001'; ConfigManagerErrorCode=0; Present=$true } }
        'Win32_VideoController' { return [pscustomobject]@{ PNPDeviceID='ROOT\DISPLAY\0001'; CurrentHorizontalResolution=5120; CurrentVerticalResolution=2160 } }
        default { throw "unexpected query $ClassName" }
    }
}

function Get-ScheduledTask {
    [CmdletBinding()]
    param($TaskName)
    if (-not $fixtureTask.exists) { return $null }
    [pscustomobject]@{
        TaskName = $TaskName
        State = $fixtureTask.state
        Settings = [pscustomobject]@{ Enabled = $fixtureTask.enabled }
        Triggers = @([pscustomobject]@{
            Repetition = [pscustomobject]@{ Interval = ('PT{0}M{1}S' -f [int]($fixtureTask.period / 60), [int]($fixtureTask.period % 60)) }
        })
    }
}

function Get-ScheduledTaskInfo {
    [CmdletBinding()]
    param($TaskName)
    [pscustomobject]@{ LastRunTime = (Get-Date).AddMinutes(-3); LastTaskResult = 0 }
}

function New-ScheduledTaskAction {
    [CmdletBinding()]
    param($Execute, $Argument, $WorkingDirectory)
    [pscustomobject]@{ Execute=$Execute; Argument=$Argument; WorkingDirectory=$WorkingDirectory }
}

function New-ScheduledTaskTrigger {
    [CmdletBinding()]
    param([switch]$Once, $At, $RepetitionInterval)
    [pscustomobject]@{
        Repetition = [pscustomobject]@{ Interval = ('PT{0}M{1}S' -f [int]$RepetitionInterval.TotalMinutes, [int]$RepetitionInterval.Seconds) }
    }
}

function New-ScheduledTaskSettingsSet {
    [CmdletBinding()]
    param([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries, $MultipleInstances, $ExecutionTimeLimit, [switch]$StartWhenAvailable)
    [pscustomobject]@{ ExecutionTimeLimit=$ExecutionTimeLimit }
}

function New-ScheduledTaskPrincipal {
    [CmdletBinding()]
    param($UserId, $LogonType, $RunLevel)
    [pscustomobject]@{ UserId=$UserId; LogonType=$LogonType; RunLevel=$RunLevel }
}

function Register-ScheduledTask {
    [CmdletBinding()]
    param($TaskName, $Action, $Trigger, $Settings, $Principal, $Description, [switch]$Force)
    $writes.Add("Register-ScheduledTask $TaskName")
    $fixtureTask.exists = $true
    $fixtureTask.enabled = $true
    $fixtureTask.state = 'Ready'
    # Real Scheduled Tasks return ISO 8601 durations here, so the stub keeps that shape.
    $fixtureTask.period = [int]([System.Xml.XmlConvert]::ToTimeSpan($Trigger.Repetition.Interval)).TotalSeconds
}

function Unregister-ScheduledTask {
    [CmdletBinding(SupportsShouldProcess=$true)]
    param($TaskName)
    $writes.Add("Unregister-ScheduledTask $TaskName")
    $fixtureTask.exists = $false
    $fixtureTask.enabled = $false
    $fixtureTask.state = 'Missing'
    $fixtureTask.period = 0
}

function Enable-ScheduledTask {
    [CmdletBinding()]
    param($TaskName)
    $writes.Add("Enable-ScheduledTask $TaskName")
    $fixtureTask.enabled = $true
}

function Disable-ScheduledTask {
    [CmdletBinding()]
    param($TaskName)
    $writes.Add("Disable-ScheduledTask $TaskName")
    $fixtureTask.enabled = $false
}

function Invoke-Package {
    param([hashtable]$Splat)
    if (-not $Splat.ContainsKey('RepoRoot')) { $Splat['RepoRoot'] = $repoRoot }
    if (-not $Splat.ContainsKey('RepairLogPath')) { $Splat['RepairLogPath'] = (Join-Path $env:TEMP ("winbox-host-repair-fixture-{0}.log" -f $PID)) }
    $out = & $target @Splat 6>$null
    $code = $LASTEXITCODE
    $result = $null
    if ($out) { $result = (($out -join [Environment]::NewLine) | ConvertFrom-Json) }
    return @{ Code = $code; Result = $result }
}

try {
    # 1. Baseline is read-only and records the pre-change state.
    $r = Invoke-Package @{ Mode='Baseline'; BaselinePath=$baselineFile; RepairTaskName=$taskName }
    if ($r.Code -ne 0) { throw "baseline exit $($r.Code)" }
    if ($r.Result.ac_video_hex -ne '0x00000258') { throw 'baseline missed the 600 s video timeout' }
    if ($r.Result.ac_standby_hex -ne '0x00000000' -or $r.Result.ac_hibernate_hex -ne '0x00000000') { throw 'baseline standby/hibernate wrong' }
    if ($r.Result.repair_task.exists -or $r.Result.repair_task.state -ne 'Missing') { throw 'baseline invented a repair task' }
    if (-not $r.Result.virtual_display.ok) { throw 'baseline display state wrong' }
    if ($writes.Count) { throw "baseline mutated the host: $($writes -join ',')" }
    if (-not (Test-Path $baselineFile)) { throw 'baseline file not written' }

    # 2. Precheck passes on an unchanged host.
    $r = Invoke-Package @{ Mode='Precheck'; BaselinePath=$baselineFile; RepairTaskName=$taskName }
    if ($r.Code -ne 0 -or -not $r.Result.ok) { throw 'precheck failed on an unchanged host' }

    # 3. Precheck reports an out-of-band drift.
    $ac.VIDEOIDLE = 120
    $r = Invoke-Package @{ Mode='Precheck'; BaselinePath=$baselineFile; RepairTaskName=$taskName }
    if ($r.Code -ne 1 -or $r.Result.ok) { throw 'precheck missed the video timeout drift' }
    $drift = @($r.Result.items | Where-Object { $_.status -ne 'OK' })
    if ($drift.Count -ne 1 -or $drift[0].item -ne 'ac_video_hex') { throw 'precheck drift item wrong' }
    $ac.VIDEOIDLE = 600

    # 4. Apply without owner approval is refused before anything is written.
    $r = Invoke-Package @{ Mode='Apply'; BaselinePath=$baselineFile; RepairTaskName=$taskName }
    if ($r.Code -ne 2 -or $r.Result.ok -or -not $r.Result.error) { throw 'apply without approval was not refused' }
    if ($writes.Count) { throw 'refused apply still wrote to the host' }

    # 5. Apply of the power item only.
    $r = Invoke-Package @{ Mode='Apply'; Change='power'; BaselinePath=$baselineFile; RepairTaskName=$taskName; ApprovedBy='fixture'; ApprovalRef='TON-2809-fixture' }
    if ($r.Code -ne 0 -or -not $r.Result.ok) { throw 'apply power failed' }
    if (($writes -join ',') -ne 'powercfg /change monitor-timeout-ac 0') { throw "unexpected apply writes: $($writes -join ',')" }
    if ($r.Result.after.ac_video_hex -ne '0x00000000') { throw 'video timeout not cleared' }
    if ($r.Result.repair_task.exists) { throw 'power-only apply touched the repair task' }

    # 6. Rollback restores the baseline timeout in minutes.
    $writes.Clear()
    $r = Invoke-Package @{ Mode='Rollback'; Change='power'; BaselinePath=$baselineFile; RepairTaskName=$taskName; ApprovedBy='fixture'; ApprovalRef='TON-2809-fixture' }
    if ($r.Code -ne 0 -or -not $r.Result.ok) { throw 'rollback failed' }
    if (($writes -join ',') -ne 'powercfg /change monitor-timeout-ac 10') { throw "unexpected rollback writes: $($writes -join ',')" }
    if ($r.Result.after.ac_video_hex -ne '0x00000258') { throw 'video timeout not restored' }

    # 7. Apply of the repair task registers it with the requested period.
    $writes.Clear()
    $r = Invoke-Package @{ Mode='Apply'; Change='all'; BaselinePath=$baselineFile; RepairTaskName=$taskName; ApprovedBy='fixture'; ApprovalRef='TON-2809-fixture'; RepoRoot=$repoRoot; PythonExe='python.exe'; RepairTaskPeriodSeconds=300 }
    if ($r.Code -ne 0 -or -not $r.Result.ok) { throw "apply all failed: code=$($r.Code) error=$($r.Result.error) actions=$($r.Result.actions -join '|')" }
    if (-not ($writes -contains "Register-ScheduledTask $taskName")) { throw 'repair task not registered' }
    if (-not $r.Result.after.repair_task.exists -or $r.Result.after.repair_task.period_seconds -ne 300) { throw 'repair task state wrong' }

    # 8. Rollback unregisters the task the baseline did not have.
    $writes.Clear()
    $r = Invoke-Package @{ Mode='Rollback'; Change='all'; BaselinePath=$baselineFile; RepairTaskName=$taskName; ApprovedBy='fixture'; ApprovalRef='TON-2809-fixture'; RepoRoot=$repoRoot; PythonExe='python.exe' }
    if ($r.Code -ne 0 -or -not $r.Result.ok) { throw 'rollback all failed' }
    if (-not ($writes -contains "Unregister-ScheduledTask $taskName")) { throw 'repair task not unregistered' }
    if ($r.Result.after.repair_task.exists) { throw 'repair task still registered after rollback' }
    if ($r.Result.after.ac_video_hex -ne '0x00000258') { throw 'video timeout not restored' }

    # 9. Rollback re-enables a task that was disabled out of band.
    $fixtureTask.exists = $true; $fixtureTask.enabled = $true; $fixtureTask.period = 300; $fixtureTask.state = 'Ready'
    $r = Invoke-Package @{ Mode='Baseline'; BaselinePath=$baselineFile; RepairTaskName=$taskName }
    if (-not $r.Result.repair_task.exists -or -not $r.Result.repair_task.enabled) { throw 'baseline task state wrong' }
    $fixtureTask.enabled = $false
    $writes.Clear()
    $r = Invoke-Package @{ Mode='Rollback'; Change='repair-task'; BaselinePath=$baselineFile; RepairTaskName=$taskName; ApprovedBy='fixture'; ApprovalRef='TON-2809-fixture' }
    if (-not ($writes -contains "Enable-ScheduledTask $taskName")) { throw 'disabled task not re-enabled' }
    if ($r.Code -ne 0 -or -not $r.Result.ok) { throw 'rollback re-enable failed' }

    # 10. Apply on a host that is not the authorized WinBox is refused.
    $writes.Clear()
    $env:COMPUTERNAME = 'NOT-THE-WINBOX'
    $r = Invoke-Package @{ Mode='Apply'; Change='power'; BaselinePath=$baselineFile; RepairTaskName=$taskName; ApprovedBy='fixture'; ApprovalRef='TON-2809-fixture' }
    $env:COMPUTERNAME = $realHost
    if ($r.Code -ne 2 -or $r.Result.ok -or -not $r.Result.error) { throw 'apply on a foreign host was not refused' }
    if ($writes.Count) { throw 'foreign host apply wrote to the host' }

    'PASS: baseline read-only, clean precheck, drift precheck, approval gate, power apply, power rollback, task register, task unregister, task re-enable, foreign host refused (10 isolated scenarios)'
} finally {
    $env:COMPUTERNAME = $realHost
    Remove-Item $baselineFile -ErrorAction SilentlyContinue
}
