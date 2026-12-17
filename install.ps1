# Works with Windows PowerShell 5.1 and PowerShell 7.
[CmdletBinding()]
param(
    [Parameter(Position=0)]
    [ValidateSet('codex', 'claude-code', 'antigravity', 'cursor', 'all', 'runtime')]
    [string] $Target = 'all'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$PSNativeCommandUseErrorActionPreference = $false
$windowsHost = [Environment]::OSVersion.Platform -eq 'Win32NT'
$profileDir = if ($windowsHost) { $env:USERPROFILE } else { $HOME }
if (-not [IO.Path]::IsPathRooted($profileDir)) { throw 'A local user profile is required.' }

function Find-Application([string] $Name) {
    if ($windowsHost) { $Name += '.exe' }
    $app = Get-Command -Name $Name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($app) { $app.Source }
}

function Invoke-Checked([string] $Program, [string[]] $Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE." }
}

function Get-LocalEntry([string] $Path) {
    Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
}

$source = $PSScriptRoot
$runtime = $Target -eq 'runtime'
if ($runtime) {
    if (-not $source) { throw 'Run runtime from a local copy of install.ps1.' }
    # A client may link to the skill. Anchor the environment to the actual copy.
    $root = Get-LocalEntry $source
    if ($root.LinkType -in 'Junction', 'SymbolicLink' -and $root.Target) {
        $source = [IO.Path]::GetFullPath([IO.Path]::Combine($root.Parent.FullName, [string]$root.Target))
    }
    $skill = $source
} else {
    $skill = [IO.Path]::GetFullPath((Join-Path $profileDir '.agents/skills/download-anything'))
}
$marker = Join-Path $skill '.installed-by-download-anything'
$venv = Join-Path $skill '.venv'
$bin = if ($windowsHost) { 'Scripts' } else { 'bin' }
$python = if ($windowsHost) { Join-Path $venv 'Scripts/python.exe' } else { Join-Path $venv 'bin/python' }
$linkType = if ($windowsHost) { 'Junction' } else { 'SymbolicLink' }
$clients = @{
    'claude-code' = '.claude/skills/download-anything'
    'antigravity' = '.gemini/config/skills/download-anything'
    'cursor' = '.cursor/skills/download-anything'
}

# Check all selected entry points before changing the shared environment.
$existing = Get-LocalEntry $skill
if ($existing -and (($existing.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
    (-not $runtime -and -not (Test-Path -LiteralPath $marker -PathType Leaf)))) {
    throw "Refusing to overwrite an unmanaged installation at $skill."
}
$links = foreach ($client in $clients.Keys) {
    if ($Target -ne 'all' -and $Target -ne $client) { continue }
    $link = Join-Path $profileDir $clients[$client]
    $entry = Get-LocalEntry $link
    if (-not $entry) { $link }
    elseif ($entry.LinkType -ne $linkType -or [string]$entry.Target -ne $skill) {
        throw "Refusing to overwrite $link."
    }
}

$temp = Join-Path ([IO.Path]::GetTempPath()) ('download-anything-' + [guid]::NewGuid().ToString('N'))
$null = [IO.Directory]::CreateDirectory($temp)
try {
    if (-not $source) {
        $zip = Join-Path $temp 'source.zip'
        Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/jiangbo9510/download-anything/archive/refs/heads/main.zip' -OutFile $zip
        Expand-Archive -LiteralPath $zip -DestinationPath $temp
        $source = Join-Path $temp 'download-anything-main'
    }
    $scripts = Join-Path $source 'scripts'
    $files = @('docs/requirements.md', 'agents/openai.yaml')
    $files += @(Get-ChildItem -LiteralPath $scripts -Filter '*.py' -File | ForEach-Object { 'scripts/' + $_.Name })
    if ('scripts/download.py' -notin $files) { throw 'Missing installation file: scripts/download.py' }
    $files += 'SKILL.md'
    foreach ($file in $files) {
        if (-not (Test-Path -LiteralPath (Join-Path $source $file) -PathType Leaf)) {
            throw "Missing installation file: $file"
        }
    }
    $protected = @('.installed-by-download-anything', '.venv', ".venv/$bin", '.venv/renderer', 'scripts', 'agents', 'docs', 'requirements.txt')
    if ($windowsHost) { $protected += '.venv/Scripts/python.exe' }
    foreach ($path in ($protected + $files)) {
        $entry = Get-LocalEntry (Join-Path $skill $path)
        if ($entry -and (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            (($path -in $files -or $path -eq 'requirements.txt') -and $entry.LinkType -eq 'HardLink'))) {
            throw "Refusing to follow an existing link at $path."
        }
    }

    $uv = Find-Application 'uv'
    if (-not $uv -and -not (Test-Path -LiteralPath $python -PathType Leaf)) {
        $basePython = $null
        $names = if ($windowsHost) { 'py', 'python' } else { 'python3' }
        foreach ($name in $names) {
            $candidate = Find-Application $name
            if (-not $candidate -or $candidate -like '*\Microsoft\WindowsApps\python.exe') { continue }
            & $candidate -I -c 'import sys, venv; sys.exit(sys.version_info < (3, 11))'
            if ($LASTEXITCODE -eq 0) { $basePython = $candidate; break }
        }
        if (-not $basePython) {
            if (-not $windowsHost -or -not [Environment]::Is64BitOperatingSystem) {
                throw 'Install uv or Python 3.11+ with venv and pip.'
            }
            # Use a verified temporary uv binary without changing the system PATH.
            $archive = Join-Path $temp 'uv.zip'
            Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/astral-sh/uv/releases/download/0.13.16/uv-x86_64-pc-windows-msvc.zip' -OutFile $archive
            if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne '340717c4fb84fe07e4ffe8fa44c2108626992f7a0c8607dfe780ff7cb915c351') {
                throw 'uv download failed SHA-256 verification.'
            }
            $uvDir = Join-Path $temp 'uv'
            Expand-Archive -LiteralPath $archive -DestinationPath $uvDir
            $uv = Join-Path $uvDir 'uv.exe'
        }
    }

    if (-not $runtime -and -not $existing) {
        $null = [IO.Directory]::CreateDirectory($skill)
        [IO.File]::WriteAllText($marker, '')
    }
    $requirements = Join-Path $source 'docs/requirements.md'
    $ffmpeg = Find-Application 'ffmpeg'
    $ffprobe = Find-Application 'ffprobe'
    if ($ffmpeg -and $ffprobe -and ([IO.Path]::GetDirectoryName($ffmpeg) -eq [IO.Path]::GetDirectoryName($ffprobe))) {
        $filtered = Join-Path $temp 'requirements.txt'
        Get-Content -LiteralPath $requirements | Where-Object { $_ -notmatch '^ffmpeg-binaries[>=]' } |
            Set-Content -LiteralPath $filtered -Encoding Ascii
        $requirements = $filtered
    }
    if ($uv) {
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            Invoke-Checked $uv @('venv', '--python', '3.13', $venv)
        }
        Invoke-Checked $uv @('pip', 'install', '--python', $python, '--upgrade', '-r', $requirements)
    } else {
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            Invoke-Checked $basePython @('-I', '-m', 'venv', $venv)
        }
        & $python -I -c "import importlib.util, sys; sys.exit(importlib.util.find_spec('pip') is None)"
        if ($LASTEXITCODE -ne 0) { Invoke-Checked $python @('-I', '-m', 'ensurepip') }
        Invoke-Checked $python @('-I', '-m', 'pip', 'install', '--upgrade', '-r', $requirements)
    }

    $check = @'
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import gallery_dl, packaging, playwright, yt_dlp
import browser_session, download, snapshot
from components import Components, TOOLS
download.setup()
components = Components()
for name in TOOLS:
    # The OS may take longer to start a newly installed binary the first time.
    if components.local(name, timeout=60)['availability'] != 'available':
        raise SystemExit(name + ' failed its local version check.')
'@
    Invoke-Checked $python @('-I', '-c', $check, $scripts)

    $oldRenderer = $env:PLAYWRIGHT_BROWSERS_PATH
    try {
        $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $venv 'renderer'
        & $python -I -m playwright install --only-shell chromium
        if ($LASTEXITCODE -ne 0) { Write-Warning 'Some dynamic images may be unavailable. Rerun the installer to retry.' }
    } finally {
        $env:PLAYWRIGHT_BROWSERS_PATH = $oldRenderer
    }

    if ($runtime) {
        Write-Output "Prepared download-anything runtime at $venv"
    } else {
        foreach ($file in $files) {
            $name = if ($file -eq 'docs/requirements.md') { 'requirements.txt' } else { $file }
            $destination = Join-Path $skill $name
            $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination))
            [IO.File]::Copy((Join-Path $source $file), $destination, $true)
        }
        foreach ($link in $links) {
            $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($link))
            $null = New-Item -ItemType $linkType -Path $link -Value $skill
        }
        Write-Output "Installed download-anything at $skill"
    }
    Write-Output "& '$python' '$(Join-Path $skill 'scripts/download.py')' --doctor"
} finally {
    Remove-Item -LiteralPath $temp -Recurse -Force
}
