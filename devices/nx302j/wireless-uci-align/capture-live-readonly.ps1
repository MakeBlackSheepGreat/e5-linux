param(
    [string] $OutputPath
)

$ErrorActionPreference = 'Stop'

$allowedRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$probePath = Join-Path $PSScriptRoot 'probe-readonly.sh'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..\..'))
$sshHelper = Join-Path $repoRoot 'tools\nx302j-ssh.ps1'

if (-not (Test-Path -LiteralPath $probePath -PathType Leaf)) {
    throw "Probe script is missing: $probePath"
}
if (-not (Test-Path -LiteralPath $sshHelper -PathType Leaf)) {
    throw "USB SSH helper is missing: $sshHelper"
}

if ([string]::IsNullOrWhiteSpace($OutputPath)) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $OutputPath = Join-Path $PSScriptRoot "artifacts\live-readonly-$stamp.txt"
}
$resolvedOutput = [IO.Path]::GetFullPath($OutputPath)
if (-not $resolvedOutput.StartsWith(
    $allowedRoot + [IO.Path]::DirectorySeparatorChar,
    [StringComparison]::OrdinalIgnoreCase
)) {
    throw "Output must stay under $allowedRoot"
}

$outputDirectory = Split-Path -Parent $resolvedOutput
[IO.Directory]::CreateDirectory($outputDirectory) | Out-Null

$shellPath = (Get-Process -Id $PID).Path
$startInfo = [Diagnostics.ProcessStartInfo]::new()
$startInfo.FileName = $shellPath
$startInfo.WorkingDirectory = $repoRoot
foreach ($argument in @(
    '-NoProfile',
    '-NonInteractive',
    '-File',
    $sshHelper,
    'sh -s'
)) {
    $startInfo.ArgumentList.Add($argument)
}
$startInfo.UseShellExecute = $false
$startInfo.RedirectStandardInput = $true
$startInfo.RedirectStandardOutput = $true
$startInfo.RedirectStandardError = $true
$startInfo.StandardInputEncoding = [Text.UTF8Encoding]::new($false)
$startInfo.StandardOutputEncoding = [Text.Encoding]::UTF8
$startInfo.StandardErrorEncoding = [Text.Encoding]::UTF8

$process = [Diagnostics.Process]::Start($startInfo)
$probeText = [IO.File]::ReadAllText($probePath, [Text.Encoding]::UTF8)
$process.StandardInput.Write($probeText)
$process.StandardInput.Close()
$stdout = $process.StandardOutput.ReadToEnd()
$stderr = $process.StandardError.ReadToEnd()
$process.WaitForExit()

if ($process.ExitCode -ne 0) {
    throw "Read-only probe failed with exit code $($process.ExitCode): $stderr"
}
if ([string]::IsNullOrWhiteSpace($stdout)) {
    throw 'Read-only probe returned no output.'
}

[IO.File]::WriteAllText(
    $resolvedOutput,
    $stdout,
    [Text.UTF8Encoding]::new($false)
)
Write-Output $resolvedOutput
