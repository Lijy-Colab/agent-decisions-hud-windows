[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\AgentDecisionsHUD'),
    [switch]$PurgeData,
    [switch]$NoShortcuts
)

$ErrorActionPreference = 'Stop'
$applicationId = 'agent-decisions-hud-windows'
$resolved = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
if ($resolved -eq [IO.Path]::GetPathRoot($resolved).TrimEnd('\') -or
    $resolved -eq $env:USERPROFILE -or $resolved -eq $env:LOCALAPPDATA) {
    throw "Choose the application's installation directory: $resolved"
}
$marker = Join-Path $resolved '.agent-decisions-hud-install.json'
if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
    throw "This directory has no Agent Decisions HUD installation marker: $resolved"
}
$metadata = Get-Content -Raw -LiteralPath $marker | ConvertFrom-Json
if ($metadata.application_id -ne $applicationId -or
    [IO.Path]::GetFullPath($metadata.install_dir).TrimEnd('\') -ne $resolved) {
    throw 'The installation marker does not match this application directory.'
}
if ((Get-Item -LiteralPath $resolved).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw 'The installation directory is a link. Remove it manually.'
}
$links = @(Get-ChildItem -LiteralPath $resolved -Force -Recurse | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
if ($links.Count) { throw 'The installation contains filesystem links. Remove those links before uninstalling.' }

$entrypoint = Join-Path $resolved 'src\windows_hud.py'
$pattern = '(?i)(?:^|[\s"])' + [regex]::Escape($entrypoint) + '(?:[\s"]|$)'
$running = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.Name -match '^pythonw?([0-9.]+)?\.exe$' -and $_.CommandLine -match $pattern
})
if ($running.Count -and (Test-Path -LiteralPath $entrypoint -PathType Leaf) -and (Test-Path -LiteralPath $metadata.python -PathType Leaf)) {
    $ports = foreach ($process in $running) {
        $portMatch = [regex]::Match($process.CommandLine, '(?i)(?:^|\s)"?--port"?(?:=|\s+)"?(\d+)"?(?=\s|$)')
        if ($portMatch.Success) {
            [int]$portMatch.Groups[1].Value
        } elseif ($env:AGENT_HUD_PORT -match '^\d+$') {
            [int]$env:AGENT_HUD_PORT
        } else {
            8790
        }
    }
    foreach ($port in @($ports | Sort-Object -Unique)) {
        & $metadata.python -X utf8 $entrypoint --quit --port $port
    }
}
$deadline = [DateTime]::UtcNow.AddSeconds(10)
do {
    $processes = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^pythonw?([0-9.]+)?\.exe$' -and $_.CommandLine -match $pattern
    })
    if (-not $processes.Count) { break }
    Start-Sleep -Milliseconds 250
} while ([DateTime]::UtcNow -lt $deadline)
if ($processes.Count) { throw 'The HUD is still running. Quit it from its tray menu and retry.' }

if (-not $NoShortcuts) {
    $shell = New-Object -ComObject WScript.Shell
    foreach ($shortcutPath in @(
        (Join-Path ([Environment]::GetFolderPath('Programs')) 'Agent Decisions HUD.lnk'),
        (Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Agent Decisions HUD.lnk')
    )) {
        if (Test-Path -LiteralPath $shortcutPath -PathType Leaf) {
            $shortcut = $shell.CreateShortcut($shortcutPath)
            if ($shortcut.Arguments -match $pattern) {
                Remove-Item -LiteralPath $shortcutPath
            }
        }
    }
}
$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$startup = Get-ItemProperty -LiteralPath $runKey -Name 'AgentDecisionsHUD' -ErrorAction SilentlyContinue
if ($startup -and $startup.AgentDecisionsHUD -match $pattern) {
    Remove-ItemProperty -LiteralPath $runKey -Name 'AgentDecisionsHUD'
}

# The marker above establishes ownership, and the resolved directory was checked
# against drive roots, user roots, and filesystem links before recursive removal.
Remove-Item -LiteralPath $resolved -Recurse -Force
Write-Host "Uninstalled Agent Decisions HUD from $resolved"
if ($PurgeData) {
    $localRoot = [IO.Path]::GetFullPath($env:LOCALAPPDATA).TrimEnd('\')
    $dataPath = [IO.Path]::GetFullPath((Join-Path $localRoot 'AgentDecisionsHUD'))
    if ([IO.Path]::GetDirectoryName($dataPath) -ne $localRoot) { throw 'Unexpected data directory.' }
    if (Test-Path -LiteralPath $dataPath) {
        if ((Get-Item -LiteralPath $dataPath).Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'The data directory is a link. Remove it manually.'
        }
        $dataLinks = @(Get-ChildItem -LiteralPath $dataPath -Force -Recurse | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint })
        if ($dataLinks.Count) { throw 'The data directory contains filesystem links. Remove those links before purging data.' }
        Remove-Item -LiteralPath $dataPath -Recurse -Force
        Write-Host 'Removed the local statistics cache and HUD preferences.'
    }
} else {
    Write-Host 'Your local statistics cache and HUD preferences were preserved.'
}
