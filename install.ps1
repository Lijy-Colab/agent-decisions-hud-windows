[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\AgentDecisionsHUD'),
    [switch]$NoLaunch,
    [switch]$NoShortcuts
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$applicationId = 'agent-decisions-hud-windows'
$repository = 'Lijy-Colab/agent-decisions-hud-windows'
$stagingDirectory = $null

function Assert-ApplicationDirectory([string]$Path) {
    $resolved = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    $root = [IO.Path]::GetPathRoot($resolved).TrimEnd('\')
    if ($resolved -eq $root -or $resolved -eq $env:USERPROFILE -or $resolved -eq $env:LOCALAPPDATA) {
        throw "Choose a dedicated installation directory: $resolved"
    }
    if (Test-Path -LiteralPath $resolved) {
        $item = Get-Item -LiteralPath $resolved
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Installation path must be an ordinary directory: $resolved"
        }
        $marker = Join-Path $resolved '.agent-decisions-hud-install.json'
        if (Get-ChildItem -LiteralPath $resolved -Force | Select-Object -First 1) {
            if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
                throw "Directory contains other files. Choose an empty directory: $resolved"
            }
            $installed = Get-Content -Raw -LiteralPath $marker | ConvertFrom-Json
            if ($installed.application_id -ne $applicationId -or
                [IO.Path]::GetFullPath($installed.install_dir).TrimEnd('\') -ne $resolved) {
                throw "Directory belongs to another application: $resolved"
            }
        }
    }
    return $resolved
}

function Find-Python {
    $candidates = @()
    foreach ($name in @('py.exe', 'python.exe', 'python3.exe')) {
        $command = Get-Command $name -ErrorAction SilentlyContinue
        if ($command) {
            $prefix = @()
            if ($name -eq 'py.exe') { $prefix = @('-3') }
            $candidates += [pscustomobject]@{ Command = $command.Source; Prefix = $prefix }
        }
    }
    $probe = "import json,sys,tkinter; assert sys.version_info >= (3,10); print(json.dumps({'executable':sys.executable}))"
    foreach ($candidate in $candidates) {
        try {
            $probeArguments = @($candidate.Prefix) + @('-c', $probe)
            $output = & $candidate.Command @probeArguments 2>$null
            if ($LASTEXITCODE -ne 0) { continue }
            $info = ($output -join "`n") | ConvertFrom-Json
            $python = [IO.Path]::GetFullPath($info.executable)
            $pythonw = Join-Path ([IO.Path]::GetDirectoryName($python)) 'pythonw.exe'
            if (Test-Path -LiteralPath $pythonw -PathType Leaf) {
                return [pscustomobject]@{ Console = $python; Windowed = $pythonw }
            }
        } catch {
            continue
        }
    }
    throw 'Python 3.10 or newer with Tkinter and pythonw.exe is required. Install Python from https://www.python.org/downloads/windows/ and include Tcl/Tk.'
}

function Get-SourceDirectory {
    if ($PSScriptRoot -and (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'src\windows_hud.py'))) {
        return $PSScriptRoot
    }
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    $script:stagingDirectory = Join-Path $tempRoot ('agent-decisions-install-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $script:stagingDirectory | Out-Null
    $archivePath = Join-Path $script:stagingDirectory 'source.zip'
    Write-Host "Downloading $repository..."
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -Uri "https://github.com/$repository/archive/refs/heads/main.zip" -OutFile $archivePath -UseBasicParsing
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($archivePath)
    try {
        $boundary = $script:stagingDirectory + '\'
        foreach ($entry in $archive.Entries) {
            $destination = [IO.Path]::GetFullPath((Join-Path $script:stagingDirectory $entry.FullName))
            if (-not $destination.StartsWith($boundary, [StringComparison]::OrdinalIgnoreCase)) {
                throw 'The source archive contains an invalid path.'
            }
        }
    } finally {
        $archive.Dispose()
    }
    Expand-Archive -LiteralPath $archivePath -DestinationPath $script:stagingDirectory
    $source = Join-Path $script:stagingDirectory 'agent-decisions-hud-windows-main'
    if (-not (Test-Path -LiteralPath (Join-Path $source 'src\windows_hud.py') -PathType Leaf)) {
        throw 'The downloaded archive does not contain the Windows application.'
    }
    return $source
}

function Stop-InstalledApplication([string]$Path, [string]$Python) {
    $entrypoint = Join-Path $Path 'src\windows_hud.py'
    if (-not (Test-Path -LiteralPath $entrypoint -PathType Leaf)) { return }
    $pattern = '(?i)(?:^|[\s"])' + [regex]::Escape($entrypoint) + '(?:[\s"]|$)'
    $running = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        $_.Name -match '^pythonw?([0-9.]+)?\.exe$' -and $_.CommandLine -match $pattern
    })
    if (-not $running.Count) { return }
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
        & $Python -X utf8 $entrypoint --quit --port $port
    }
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $processes = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -match '^pythonw?([0-9.]+)?\.exe$' -and $_.CommandLine -match $pattern
        })
        if (-not $processes.Count) { return }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    throw 'The installed HUD is still running. Quit it from its tray menu, then rerun the installer.'
}

function Write-Shortcut([string]$Path, [string]$Pythonw, [string]$Destination) {
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $Pythonw
    $shortcut.Arguments = '-X utf8 "' + (Join-Path $Destination 'src\windows_hud.py') + '"'
    $shortcut.WorkingDirectory = $Destination
    $shortcut.Description = 'Agent Decisions HUD - local coding-agent decision counter'
    $shortcut.IconLocation = $Pythonw + ',0'
    $shortcut.Save()
}

try {
    if ($env:OS -ne 'Windows_NT') { throw 'Run install.ps1 on Windows.' }
    $InstallDir = Assert-ApplicationDirectory $InstallDir
    $python = Find-Python
    $sourceDirectory = Get-SourceDirectory
    foreach ($required in @('src\collector.py', 'src\autonomy.py', 'src\server.py', 'src\windows_hud.py', 'uninstall.ps1', 'start.cmd', 'LICENSE')) {
        if (-not (Test-Path -LiteralPath (Join-Path $sourceDirectory $required) -PathType Leaf)) {
            throw "Missing application source: $required"
        }
    }
    Stop-InstalledApplication $InstallDir $python.Console
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    $metadata = [ordered]@{
        application_id = $applicationId
        install_dir = $InstallDir
        python = $python.Console
        pythonw = $python.Windowed
        installed_at = [DateTime]::UtcNow.ToString('o')
    }
    $markerPath = Join-Path $InstallDir '.agent-decisions-hud-install.json'
    $markerPending = $markerPath + '.new-' + [Guid]::NewGuid().ToString('N')
    $metadata | ConvertTo-Json | Set-Content -LiteralPath $markerPending -Encoding UTF8
    Move-Item -LiteralPath $markerPending -Destination $markerPath -Force
    $sourceTarget = Join-Path $InstallDir 'src'
    if ((Test-Path -LiteralPath $sourceTarget) -and ((Get-Item -LiteralPath $sourceTarget).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'The installed src directory is a link. Choose an ordinary installation directory.'
    }
    New-Item -ItemType Directory -Path $sourceTarget -Force | Out-Null
    foreach ($relative in @('src\collector.py', 'src\autonomy.py', 'src\server.py', 'src\windows_hud.py', 'uninstall.ps1', 'start.cmd', 'LICENSE')) {
        $destination = Join-Path $InstallDir $relative
        $pending = $destination + '.new-' + [Guid]::NewGuid().ToString('N')
        Copy-Item -LiteralPath (Join-Path $sourceDirectory $relative) -Destination $pending
        Move-Item -LiteralPath $pending -Destination $destination -Force
    }
    if (-not $NoShortcuts) {
        $startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Agent Decisions HUD.lnk'
        $desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Agent Decisions HUD.lnk'
        Write-Shortcut $startMenu $python.Windowed $InstallDir
        Write-Shortcut $desktop $python.Windowed $InstallDir
    }
    $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $startup = Get-ItemProperty -LiteralPath $runKey -Name 'AgentDecisionsHUD' -ErrorAction SilentlyContinue
    $entrypoint = Join-Path $InstallDir 'src\windows_hud.py'
    if ($startup) {
        $scriptPattern = '(?i)(?:^|[\s"])(' + [regex]::Escape($entrypoint) + ')(?=[\s"]|$)'
        $scriptMatch = [regex]::Match($startup.AgentDecisionsHUD, $scriptPattern)
        if ($scriptMatch.Success) {
            $argumentEnd = $scriptMatch.Groups[1].Index + $scriptMatch.Groups[1].Length
            $suffix = $startup.AgentDecisionsHUD.Substring($argumentEnd)
            if ($suffix.StartsWith('"')) { $suffix = $suffix.Substring(1) }
            $startupCommand = '"' + $python.Windowed + '" -X utf8 "' + $entrypoint + '"' + $suffix
            Set-ItemProperty -LiteralPath $runKey -Name 'AgentDecisionsHUD' -Value $startupCommand
        }
    }
    Write-Host "Installed Agent Decisions HUD at $InstallDir"
    Write-Host 'Dashboard: http://127.0.0.1:8790'
    Write-Host ('Application log: ' + (Join-Path $env:LOCALAPPDATA 'AgentDecisionsHUD\hud.log'))
    if (-not $NoLaunch) {
        $arguments = '-X utf8 "' + (Join-Path $InstallDir 'src\windows_hud.py') + '"'
        Start-Process -FilePath $python.Windowed -ArgumentList $arguments -WorkingDirectory $InstallDir -WindowStyle Hidden
    }
} finally {
    if ($stagingDirectory -and (Test-Path -LiteralPath $stagingDirectory)) {
        $cleanup = [IO.Path]::GetFullPath($stagingDirectory)
        $tempBoundary = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\') + '\'
        if (-not $cleanup.StartsWith($tempBoundary, [StringComparison]::OrdinalIgnoreCase) -or
            [IO.Path]::GetFileName($cleanup) -notmatch '^agent-decisions-install-[a-f0-9]{32}$') {
            throw "Unexpected installer staging directory: $cleanup"
        }
        Remove-Item -LiteralPath $cleanup -Recurse -Force
    }
}
