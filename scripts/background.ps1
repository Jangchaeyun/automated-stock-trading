# 로컬 개발용: 백엔드(uvicorn)·프론트(vite)를 창 없이 시작·중지·상태 확인.
# 백엔드를 끄면 자동매매 루프도 함께 멈춘다.
#
#   .\scripts\background.ps1 start                 # 둘 다 시작
#   .\scripts\background.ps1 start -Target frontend
#   .\scripts\background.ps1 stop -Target frontend  # UI만 끔 (자동매매 유지)
#   .\scripts\background.ps1 stop -Target backend   # 자동매매까지 멈춤
#   .\scripts\background.ps1 status
param(
    [ValidateSet("start", "stop", "status")][string]$Action = "status",
    [ValidateSet("all", "backend", "frontend")][string]$Target = "all"
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
$viteJs = Join-Path $root "frontend\node_modules\vite\bin\vite.js"
$node = (Get-Command node -ErrorAction SilentlyContinue).Source
$backendPort = 8000
$frontendPort = 5173
$dataDir = Join-Path $root "data"

function Get-ListenerPid([int]$port) {
    $conn = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return $null
}

function Get-ServerProcesses([string]$which) {
    $all = Get-CimInstance Win32_Process
    if ($which -eq "backend") {
        return $all | Where-Object { $_.CommandLine -like "*uvicorn*backend.main:app*" }
    }
    return $all | Where-Object {
        ($_.CommandLine -like "*vite*--port $frontendPort*") -or
        ($_.CommandLine -like "*npm*run dev*--port $frontendPort*")
    }
}

function Start-Backend {
    if (Get-ListenerPid $backendPort) { Write-Host "백엔드: 이미 실행 중 (포트 $backendPort)"; return }
    if (-not (Test-Path $python)) { Write-Host "백엔드: 가상환경을 찾지 못했습니다 ($python)"; return }
    Start-Process -FilePath $python -ArgumentList @("-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "$backendPort") `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $dataDir "uvicorn_out.log") -RedirectStandardError (Join-Path $dataDir "uvicorn_err.log")
    Write-Host "백엔드: 백그라운드로 시작했습니다 (http://127.0.0.1:$backendPort)"
}

function Start-Frontend {
    if (Get-ListenerPid $frontendPort) { Write-Host "프론트엔드: 이미 실행 중 (포트 $frontendPort)"; return }
    if (-not $node -or -not (Test-Path $viteJs)) { Write-Host "프론트엔드: node 또는 vite를 찾지 못했습니다"; return }
    Start-Process -FilePath $node -ArgumentList @("`"$viteJs`"", "--host", "127.0.0.1", "--port", "$frontendPort") `
        -WorkingDirectory (Join-Path $root "frontend") -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $dataDir "vite_out.log") -RedirectStandardError (Join-Path $dataDir "vite_err.log")
    Write-Host "프론트엔드: 백그라운드로 시작했습니다 (http://127.0.0.1:$frontendPort)"
}

function Stop-Server([string]$which) {
    if ($which -eq "backend") {
        Write-Host "백엔드를 끄면 자동매매도 함께 멈춥니다."
    }
    $procs = @(Get-ServerProcesses $which)
    if ($procs.Count -eq 0) { Write-Host "$which : 실행 중인 프로세스가 없습니다"; return }
    foreach ($p in $procs) { taskkill /PID $p.ProcessId /T /F *> $null }
    Start-Sleep -Seconds 1
    Write-Host "$which : 중지했습니다"
}

function Show-Status {
    $b = Get-ListenerPid $backendPort
    $f = Get-ListenerPid $frontendPort
    Write-Host ("백엔드    (8000): " + $(if ($b) { "실행 중 · PID $b" } else { "꺼짐" }))
    Write-Host ("프론트엔드 (5173): " + $(if ($f) { "실행 중 · PID $f" } else { "꺼짐" }))
}

$targets = if ($Target -eq "all") { @("backend", "frontend") } else { @($Target) }
switch ($Action) {
    "start" {
        foreach ($t in $targets) { if ($t -eq "backend") { Start-Backend } else { Start-Frontend } }
        Show-Status
    }
    "stop" {
        foreach ($t in $targets) { Stop-Server $t }
        Show-Status
    }
    default { Show-Status }
}
