param(
    [ValidateSet("start", "stop", "restart", "status", "install-startup", "uninstall-startup")]
    [string]$Action = "start",
    [switch]$SyncSettings
)

$MainDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ScriptPath = Join-Path $MainDir "filter_proxy.py"
$ConfigPath = Join-Path $MainDir "config.json"
$PidFile = Join-Path $MainDir "proxy.pid"
$StartupDir = [Environment]::GetFolderPath("Startup")
$StartupVbs = Join-Path $StartupDir "GET-OUT-MY-PROMPT.vbs"

$PythonCmd = Get-Command python -ErrorAction SilentlyContinue
$PythonExe = if ($PythonCmd) { $PythonCmd.Source } else { "C:\Users\Moebius\AppData\Local\Programs\Python\Python312\python.exe" }

function Get-ProxyProcess {
    if (Test-Path $PidFile) {
        $savedPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
        if ($savedPid -match '^\d+$') {
            $proc = Get-Process -Id ([int]$savedPid) -ErrorAction SilentlyContinue
            if ($proc) { return $proc }
        }
    }
    return $null
}

function Stop-Proxy {
    $proc = Get-ProxyProcess
    if ($proc) {
        Stop-Process -Id $proc.Id -Force
        Remove-Item $PidFile -ErrorAction SilentlyContinue
        Write-Output "stopped PID=$($proc.Id)"
        return
    }
    $cfg = Get-Content $ConfigPath -Raw | ConvertFrom-Json
    $port = [int]$cfg.listen_port
    $conn = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        $owner = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
        if ($owner -and $owner.ProcessName -like "python*") {
            Stop-Process -Id $owner.Id -Force
            Write-Output "stopped PID=$($owner.Id) (by port $port)"
        }
    } else {
        Write-Output "already stopped"
    }
    Remove-Item $PidFile -ErrorAction SilentlyContinue
}

function Sync-ClaudeSettingsPort {
    $cfg = Get-Content $ConfigPath -Raw | ConvertFrom-Json
    $targetUrl = "http://$($cfg.listen_host):$($cfg.listen_port)"
    $upstreamUrl = "http://$($cfg.upstream_host):$($cfg.upstream_port)"
    $claudeSettings = Join-Path $env:USERPROFILE ".claude\settings.json"
    if (-not (Test-Path $claudeSettings)) { return }
    $raw = Get-Content $claudeSettings -Raw -Encoding UTF8
    if ($raw -match [regex]::Escape($upstreamUrl)) {
        $updated = $raw -replace [regex]::Escape($upstreamUrl), $targetUrl
        Set-Content -Path $claudeSettings -Value $updated -Encoding UTF8 -NoNewline
        Write-Output "synced settings.json ANTHROPIC_BASE_URL -> $targetUrl"
    }
}

function Start-Proxy {
    $proc = Get-ProxyProcess
    if ($proc) {
        Write-Output "already running PID=$($proc.Id)"
        if ($SyncSettings) { Sync-ClaudeSettingsPort }
        return
    }
    $cfg = Get-Content $ConfigPath -Raw | ConvertFrom-Json
    $port = [int]$cfg.listen_port
    $existing = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($existing) {
        Write-Output "port $port already in use by PID=$($existing.OwningProcess)"
        if ($SyncSettings) { Sync-ClaudeSettingsPort }
        return
    }
    $p = Start-Process -FilePath $PythonExe -ArgumentList "`"$ScriptPath`"" -WindowStyle Hidden -PassThru
    Set-Content -Path $PidFile -Value $p.Id -Encoding ASCII
    Start-Sleep -Milliseconds 300
    Write-Output "started PID=$($p.Id) listening on http://$($cfg.listen_host):$port -> http://$($cfg.upstream_host):$($cfg.upstream_port)"
    if ($SyncSettings) { Sync-ClaudeSettingsPort }
}

switch ($Action) {
    "status" {
        $proc = Get-ProxyProcess
        if ($proc) {
            Write-Output "running PID=$($proc.Id)"
        } else {
            Write-Output "stopped"
        }
        if (Test-Path $StartupVbs) {
            Write-Output "startup: installed ($StartupVbs)"
        } else {
            Write-Output "startup: not installed"
        }
    }
    "stop" {
        Stop-Proxy
    }
    "start" {
        Start-Proxy
    }
    "restart" {
        Stop-Proxy
        Start-Sleep -Milliseconds 200
        Start-Proxy
    }
    "install-startup" {
        $vbsContent = "CreateObject(`"Wscript.Shell`").Run `"pwsh -NoProfile -WindowStyle Hidden -File `"`"$PSCommandPath`"`" -Action start -SyncSettings`", 0, False`r`n"
        Set-Content -Path $StartupVbs -Value $vbsContent -Encoding Unicode
        Write-Output "startup installed (Unicode): $StartupVbs"
    }
    "uninstall-startup" {
        if (Test-Path $StartupVbs) {
            Remove-Item $StartupVbs -Force
            Write-Output "startup removed: $StartupVbs"
        } else {
            Write-Output "startup not installed"
        }
    }
}
