param(
    [Parameter(Mandatory = $true)][string]$SourcePython
)

$ErrorActionPreference = 'Stop'
$mcpRepoRoot = Split-Path -Parent $PSScriptRoot
$mcpServerRoot = Join-Path $mcpRepoRoot 'Server'
$mcpRuntimeRoot = Join-Path $mcpServerRoot '.venv-runtime'
$mcpSnapshotTool = Join-Path $PSScriptRoot 'runtime_snapshot.py'
$mcpSourcePython = (Resolve-Path -LiteralPath $SourcePython).Path
if (Test-Path -LiteralPath $mcpRuntimeRoot) {
    throw '이미 준비된 실행 환경이 있습니다. 기존 환경을 덮어쓰지 않습니다.'
}
$mcpReportRoot = Join-Path $mcpRepoRoot ('reports\runtime-preparation-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $mcpReportRoot -ErrorAction Stop | Out-Null
$mcpSnapshot = Join-Path $mcpReportRoot 'production.json'
$mcpRequirements = Join-Path $mcpReportRoot 'requirements.txt'
& $mcpSourcePython -I $mcpSnapshotTool capture --snapshot $mcpSnapshot --requirements $mcpRequirements
if ($LASTEXITCODE -ne 0) { throw '운영 실행 환경 정보를 읽지 못했습니다.' }

# 별도 환경만 생성하며 운영 인터프리터와 작업 스케줄러는 변경하지 않는다.
& uv venv --python $mcpSourcePython $mcpRuntimeRoot
if ($LASTEXITCODE -ne 0) { throw '별도 실행 환경 생성에 실패했습니다.' }
$mcpRuntimePython = Join-Path $mcpRuntimeRoot 'Scripts\python.exe'
& uv pip sync --python $mcpRuntimePython $mcpRequirements
if ($LASTEXITCODE -ne 0) { throw '운영 버전 의존성 설치에 실패했습니다.' }
& uv build --wheel --out-dir $mcpReportRoot $mcpServerRoot
if ($LASTEXITCODE -ne 0) { throw '서버 실행 패키지 빌드에 실패했습니다.' }
$mcpWheel = @(Get-ChildItem -LiteralPath $mcpReportRoot -Filter '*.whl')
if ($mcpWheel.Count -ne 1) { throw '서버 실행 패키지를 확정할 수 없습니다.' }
& uv pip install --python $mcpRuntimePython --no-deps $mcpWheel[0].FullName
if ($LASTEXITCODE -ne 0) { throw '수정한 서버 패키지 설치에 실패했습니다.' }
& uv pip check --python $mcpRuntimePython
if ($LASTEXITCODE -ne 0) { throw '서버 의존성 검사에 실패했습니다.' }
& $mcpRuntimePython -I $mcpSnapshotTool verify --snapshot $mcpSnapshot
if ($LASTEXITCODE -ne 0) { throw '운영 환경과 준비한 환경의 버전이 다릅니다.' }
Copy-Item -LiteralPath $mcpSnapshot -Destination (Join-Path $mcpRuntimeRoot 'runtime-snapshot.json')
Copy-Item -LiteralPath $mcpRequirements -Destination (Join-Path $mcpRuntimeRoot 'requirements.txt')
[pscustomobject]@{Wheel = $mcpWheel[0].FullName; SHA256 = (Get-FileHash -LiteralPath $mcpWheel[0].FullName -Algorithm SHA256).Hash} |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $mcpRuntimeRoot 'runtime-package.json') -Encoding utf8
[pscustomobject]@{RuntimePython = $mcpRuntimePython; ReportRoot = $mcpReportRoot}
