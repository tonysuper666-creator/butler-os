# Exercise the shipped script with in-memory OS commands. No host mutations.
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'winbox_recovery.ps1'
$ac = @{STANDBYIDLE=0; HIBERNATEIDLE=0; VIDEOIDLE=600}
$mapping = @{'monitor-timeout-ac'='VIDEOIDLE'; 'standby-timeout-ac'='STANDBYIDLE'; 'hibernate-timeout-ac'='HIBERNATEIDLE'}
$state = @{service='Stopped'; code=22; instance='ROOT\DISPLAY\0001'; width=0; deny=$false; stuck=$false}
$writes = [Collections.Generic.List[string]]::new()
function powercfg($op, $arg1, $arg2, $arg3) {
    $global:LASTEXITCODE = 0
    if ($op -eq '/query' -and $ac.ContainsKey($arg3)) {
        return ('AC: 0x{0:x8} DC: 0x000000b4' -f $ac[$arg3])
    }
    if ($op -ne '/change' -or !$mapping.ContainsKey($arg1) -or $arg2 -ne 0) { throw 'unexpected power write' }
    $writes.Add($arg1)
    if ($state.deny) { $global:LASTEXITCODE = 5; return }
    $ac[$mapping[$arg1]] = 0
}
function Get-CimInstance($ClassName, $Filter) {
    switch ($ClassName) {
        Win32_Service { return @{State=$state.service} }
        Win32_PnPEntity { return @{DeviceID=$state.instance; ConfigManagerErrorCode=$state.code; Present=$true} }
        Win32_VideoController { return [pscustomobject]@{PNPDeviceID=$state.instance; CurrentHorizontalResolution=$state.width; CurrentVerticalResolution=2160} }
        default { throw 'unexpected query' }
    }
}
function Start-Service($Name) {
    if ($Name -ne 'ApolloService') { throw 'unexpected service' }
    $writes.Add($Name)
    $state.service = 'Running'
}
function pnputil($verb, $id) {
    if ($id -ne 'ROOT\DISPLAY\0001' -or $verb -notin @('/enable-device','/restart-device')) { throw 'unexpected device action' }
    $writes.Add($verb)
    $global:LASTEXITCODE = 0
    if (!$state.stuck) { $state.code = 0; $state.width = 5120 }
}
function Start-Sleep($Seconds) {}

$audit = & $target | ConvertFrom-Json
if ($writes.Count -or $audit.ok -or $audit.before.ac_video_hex -ne '0x00000258') { throw 'read-only drift detection failed' }
$result = & $target -Repair | ConvertFrom-Json
if (!$result.ok -or ($writes -join ',') -ne 'monitor-timeout-ac,ApolloService,/enable-device') { throw 'combined recovery failed' }
$writes.Clear()
$result = & $target -Repair | ConvertFrom-Json
if (!$result.ok -or $writes.Count) { throw 'healthy run mutated state' }
$state.width = 0
$result = & $target -Repair | ConvertFrom-Json
if (!$result.ok -or ($writes -join ',') -ne '/restart-device') { throw 'lost display mode was not restored' }
$writes.Clear()
$state.code = 43
$state.stuck = $true
$result = & $target -Repair | ConvertFrom-Json
if ($result.ok -or $result.after.virtual_display.code -ne 43 -or $writes.Count -ne 1) { throw 'persistent fault reported healthy or repair repeated' }
$writes.Clear()
$state.instance = 'ROOT\DISPLAY\0002'
$result = & $target -Repair | ConvertFrom-Json
if ($writes.Count -or $result.ok) { throw 'unexpected device accepted' }
$state.deny = $true
$state.service = 'Stopped'
$ac.HIBERNATEIDLE = 60
$result = & $target -Repair | ConvertFrom-Json
if ($result.ok -or !$result.error -or ($writes -join ',') -ne 'hibernate-timeout-ac') { throw 'permission failure did not stop repair' }
'PASS: audit, combined repair, idempotence, lost mode, failed readback, wrong instance, access denied (7 isolated scenarios)'
