param(
    [string]$HttpUrl = 'http://127.0.0.1:8080',
    [string]$TaskName = 'UnityMCP Watchdog',
    [string]$ServerPython,
    [switch]$ValidateOnly
)

$ErrorActionPreference = 'Stop'
$mcpRepoRoot = Split-Path -Parent $PSScriptRoot
$mcpServerRoot = Join-Path $mcpRepoRoot 'Server'
$mcpPython = Join-Path $mcpServerRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $mcpPython)) {
    throw 'Server/.venv 환경을 먼저 uv sync --frozen --extra dev로 준비하세요.'
}
if (!$ServerPython) {
    $ServerPython = Join-Path $mcpServerRoot '.venv-runtime\Scripts\python.exe'
}
$mcpRuntimePython = (Resolve-Path -LiteralPath $ServerPython).Path
$mcpRuntimeSnapshot = Join-Path (Split-Path -Parent (Split-Path -Parent $mcpRuntimePython)) 'runtime-snapshot.json'
& $mcpRuntimePython -I (Join-Path $PSScriptRoot 'runtime_snapshot.py') verify --snapshot $mcpRuntimeSnapshot
if ($LASTEXITCODE -ne 0) { throw '검증된 운영 버전 실행 환경이 필요합니다.' }
$mcpEndpoint = [uri]$HttpUrl
if ($mcpEndpoint.Scheme -ne 'http' -or
    $mcpEndpoint.Host -notin @('localhost', '127.0.0.1', '[::1]') -or
    $mcpEndpoint.Port -le 0 -or $mcpEndpoint.AbsolutePath -ne '/' -or
    $mcpEndpoint.UserInfo -or $mcpEndpoint.Query -or $mcpEndpoint.Fragment) {
    throw '명시적인 포트가 포함된 HTTP loopback 주소만 사용할 수 있습니다.'
}
# 교체 시 운영 버전이 바뀌었다면 사전 검증 결과를 재사용하지 않는다.
$mcpListeners = @(Get-NetTCPConnection -LocalPort $mcpEndpoint.Port -State Listen -ErrorAction SilentlyContinue |
    Select-Object -ExpandProperty OwningProcess -Unique)
if ($mcpListeners.Count -gt 1) { throw '같은 포트의 운영 프로세스를 확정할 수 없습니다.' }
if ($mcpListeners.Count -eq 1) {
    $mcpLiveProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $($mcpListeners[0])"
    if ($mcpLiveProcess.CommandLine -notmatch '^(?:"([^"\r\n]+python\.exe)"|([^\s"\r\n]+python\.exe))(?:\s|$)') {
        throw '운영 서버 인터프리터를 확인할 수 없습니다.'
    }
    $mcpLivePython = if ($Matches[1]) { $Matches[1] } else { $Matches[2] }
    & $mcpLivePython -I (Join-Path $PSScriptRoot 'runtime_snapshot.py') verify --snapshot $mcpRuntimeSnapshot
    if ($LASTEXITCODE -ne 0) { throw '사전 준비 이후 운영 버전이 바뀌었습니다. 실행 환경을 다시 검증하세요.' }
}
$mcpAccount = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($mcpAccount.Split('\')[-1] -ne 'NHN') {
    throw '이 환경의 실행 계정은 NHN이어야 합니다.'
}
$mcpLegacyArguments = '-m cli.supervisor --http-url "' + $HttpUrl + '"'
$mcpArguments = $mcpLegacyArguments + ' --server-python "' + $mcpRuntimePython + '"'
$mcpTemporaryArguments = $mcpArguments + ' --failure-threshold 36 --startup-timeout 120'
# 교체 시 확인된 임시 인수 조합도 기존 감시 작업으로 인정한다. 새 작업은 감시자 기본값을 쓴다.
$mcpKnownArguments = @($mcpLegacyArguments, $mcpArguments, $mcpTemporaryArguments)
$mcpExisting = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($mcpExisting -and ($mcpExisting.Actions.Count -ne 1 -or
    $mcpExisting.Actions.Execute -ne $mcpPython -or
    $mcpExisting.Actions.WorkingDirectory -ne $mcpServerRoot -or
    $mcpExisting.Actions.Arguments -notin $mcpKnownArguments)) {
    throw '동일한 이름의 다른 작업이 있습니다. 해당 작업을 덮어쓰지 않습니다.'
}
if ($ValidateOnly) {
    [pscustomobject]@{TaskName = $TaskName; WatchdogPython = $mcpPython;
        ServerPython = $mcpRuntimePython; Arguments = $mcpArguments;
        CurrentState = $mcpExisting.State; Validated = $true; WillActivate = $false}
    return
}
if ($mcpExisting -and $mcpExisting.State -eq 'Running') {
    throw '실행 중인 감시 작업의 설정은 교체하지 않습니다.'
}
$mcpAction = New-ScheduledTaskAction -Execute $mcpPython -Argument $mcpArguments -WorkingDirectory $mcpServerRoot
$mcpTrigger = New-ScheduledTaskTrigger -AtLogOn -User $mcpAccount
$mcpPrincipal = New-ScheduledTaskPrincipal -UserId $mcpAccount -LogonType Interactive -RunLevel Limited
$mcpSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([timespan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$mcpTask = New-ScheduledTask -Action $mcpAction -Trigger $mcpTrigger -Principal $mcpPrincipal `
    -Settings $mcpSettings -Description 'UnityMCP 공유 HTTP 서버 상태 감시와 자동 재시작'
Register-ScheduledTask -TaskName $TaskName -InputObject $mcpTask -Force -ErrorAction Stop | Out-Null
Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
