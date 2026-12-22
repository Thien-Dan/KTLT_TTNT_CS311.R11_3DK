[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)][int]$Port = 8000,
    [string]$CheckpointDbPath = 'logs/checkpoints.db',
    [string]$AgentLogDir = 'logs'
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$url = "http://127.0.0.1:$Port"
$listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    # Never interrupt an existing review or discard its in-memory GitHub session.
    try {
        $health = Invoke-RestMethod "$url/healthz" -TimeoutSec 5
    } catch {
        throw "Cong $Port dang duoc su dung nhung khong phan hoi. Khong tu dong dung tien trinh dang chay."
    }
    if ($health.status -ne 'ok') { throw "Dich vu tai $url chua san sang." }
    [pscustomobject]@{ Started = $false; Url = $url; ProcessId = @($listener)[0].OwningProcess }
    return
}

$venvPython = Join-Path $projectRoot '.venv/Scripts/python.exe'
$useVenv = Test-Path -LiteralPath $venvPython
if (-not $useVenv) {
    $uvPath = (Get-Command uv -CommandType Application -ErrorAction Stop).Source
}
$logRoot = Join-Path $projectRoot 'logs/dev-server'
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$stdoutPath = Join-Path $logRoot "backend-$Port-$stamp.stdout.log"
$stderrPath = Join-Path $logRoot "backend-$Port-$stamp.stderr.log"
$environmentValues = @{
    LITELLM_LOCAL_MODEL_COST_MAP = 'True'
    CHECKPOINT_DB_PATH = $CheckpointDbPath
    AGENT_LOG_DIR = $AgentLogDir
}
$previousValues = @{}
try {
    foreach ($name in $environmentValues.Keys) {
        $previousValues[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $environmentValues[$name], 'Process')
    }
    if ($useVenv) {
        $executable = $venvPython
        $arguments = @('-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', "$Port", '--no-access-log')
    } else {
        $executable = $uvPath
        $arguments = @('run', '--no-project', '--with-requirements', 'requirements.txt',
            'python', '-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', "$Port", '--no-access-log')
    }
    # Server logs go directly to files, not to the terminal pipe.
    $server = Start-Process -FilePath $executable -ArgumentList $arguments -WorkingDirectory $projectRoot `
        -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath -PassThru
} finally {
    foreach ($name in $previousValues.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previousValues[$name], 'Process')
    }
}
[pscustomobject]@{
    Started = $true
    Url = $url
    LauncherProcessId = $server.Id
    StdoutLog = $stdoutPath
    StderrLog = $stderrPath
}
# Keep the launcher alive in terminals that clean up child processes on exit.
Wait-Process -Id $server.Id
