param([switch]$Repair)
$ErrorActionPreference = 'Stop'
$adapter = 'SudoMaker Virtual Display Adapter'
$instance = 'ROOT\DISPLAY\0001'
$actions = [Collections.Generic.List[string]]::new()

function Read-AC($group, $setting) {
    $lines = powercfg /query SCHEME_CURRENT $group $setting
    if ($LASTEXITCODE -ne 0) { throw "powercfg query $setting failed ($LASTEXITCODE)" }
    # The final two indices are AC and DC in both Chinese and English.
    $values = [regex]::Matches(($lines -join ' '), '0x[0-9a-fA-F]{8}\b')
    if ($values.Count -lt 2) { throw "Missing AC/DC indices for $setting" }
    return $values[$values.Count - 2].Value.ToLowerInvariant()
}

function Read-Display {
    $devices = @(Get-CimInstance Win32_PnPEntity -Filter "Name='$adapter' AND PNPClass='Display'")
    $device = $null
    if ($devices.Count -eq 1 -and $devices[0].DeviceID -eq $instance) { $device = $devices[0] }
    $video = Get-CimInstance Win32_VideoController -Filter "Name='$adapter'" | Where-Object PNPDeviceID -eq $instance
    $service = Get-CimInstance Win32_Service -Filter "Name='ApolloService'"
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

function Read-State {
    return [ordered]@{
        ac_standby_hex = Read-AC SUB_SLEEP STANDBYIDLE
        ac_hibernate_hex = Read-AC SUB_SLEEP HIBERNATEIDLE
        ac_video_hex = Read-AC SUB_VIDEO VIDEOIDLE
        virtual_display = Read-Display
    }
}

$before = $null
$after = $null
$failure = $null
try {
    if ($Repair -and $env:COMPUTERNAME -ne 'example-org') { throw 'Repair is restricted to the WinBox host' }
    $before = Read-State
    $after = $before
    if ($Repair) {
        $settings = [ordered]@{ac_standby_hex='standby-timeout-ac'; ac_hibernate_hex='hibernate-timeout-ac'; ac_video_hex='monitor-timeout-ac'}
        foreach ($key in $settings.Keys) {
            if ($before[$key] -eq '0x00000000') { continue }
            $actions.Add($settings[$key])
            $null = powercfg /change $settings[$key] 0
            if ($LASTEXITCODE -ne 0) { throw "powercfg change $key failed ($LASTEXITCODE)" }
        }
        $display = $before.virtual_display
        $verb = $null
        if ($display.service -eq 'Stopped') {
            $actions.Add('start ApolloService')
            Start-Service -Name ApolloService
            $display = Read-Display
        }
        if ($display.service -eq 'Running' -and $display.instance -eq $instance -and $display.present -and $null -ne $display.code) {
            if ($display.code -eq 22) { $verb = '/enable-device' }
            if ($display.code -in @(10, 31, 43) -or ($display.code -eq 0 -and !$display.ok)) { $verb = '/restart-device' }
            if ($verb) {
                $actions.Add("$verb $instance")
                $null = pnputil $verb $instance
                if ($LASTEXITCODE -ne 0) { throw "pnputil $verb failed ($LASTEXITCODE)" }
            }
        }
        $after = Read-State
        # PnP and Apollo can take a few seconds to publish the new mode.
        for ($i = 0; $i -lt 5 -and !$after.virtual_display.ok -and ($verb -or $actions.Contains('start ApolloService')); $i++) {
            Start-Sleep -Seconds 1
            $after.virtual_display = Read-Display
        }
    }
} catch {
    $failure = $_.Exception.Message
    $after = $null
    if ($before) { try { $after = Read-State } catch {} }
}
$ok = !$failure -and $after -and $after.ac_standby_hex -eq '0x00000000' -and
    $after.ac_hibernate_hex -eq '0x00000000' -and $after.ac_video_hex -eq '0x00000000' -and $after.virtual_display.ok
[ordered]@{ok=[bool]$ok; before=$before; after=$after; actions=$actions.ToArray(); error=$failure} | ConvertTo-Json -Depth 4 -Compress
