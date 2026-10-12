param(
    [string]$HttpUrl = 'http://127.0.0.1:8080',
    [string]$TaskName = 'UnityMCP Watchdog'
)

$mcpRepoRoot = Split-Path -Parent $PSScriptRoot
$mcpServerRoot = Join-Path $mcpRepoRoot 'Server'
$mcpPython = Join-Path $mcpServerRoot '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $mcpPython)) {
    throw 'Server/.venv 환경을 먼저 uv sync --frozen --extra dev로 준비하세요.'
}
$mcpEndpoint = [uri]$HttpUrl
if ($mcpEndpoint.Scheme -ne 'http' -or
    $mcpEndpoint.Host -notin @('localhost', '127.0.0.1', '[::1]') -or
    $mcpEndpoint.Port -le 0 -or $mcpEndpoint.AbsolutePath -ne '/' -or
    $mcpEndpoint.UserInfo -or $mcpEndpoint.Query -or $mcpEndpoint.Fragment) {
    throw '명시적인 포트가 포함된 HTTP loopback 주소만 사용할 수 있습니다.'
}
$mcpAccount = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($mcpAccount.Split('\')[-1] -ne 'NHN') {
    throw '이 환경의 실행 계정은 NHN이어야 합니다.'
}
$mcpArguments = '-m cli.supervisor --http-url "' + $HttpUrl + '"'
$mcpExisting = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($mcpExisting -and ($mcpExisting.Actions.Execute -ne $mcpPython -or
    $mcpExisting.Actions.Arguments -ne $mcpArguments)) {
    throw '동일한 이름의 다른 작업이 있습니다. 해당 작업을 덮어쓰지 않습니다.'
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
