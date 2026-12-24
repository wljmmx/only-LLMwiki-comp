# ============================================================
# OpsKG 环境一键启动脚本（Windows / PowerShell 5.1）
# 固化配置：Ollama 模型路径 + Neo4j + 后端 + 前端
# 用法：右键"使用 PowerShell 运行"，或 powershell -File start-all.ps1
# ============================================================

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $ProjectRoot 'backend'
$FrontendDir = Join-Path $ProjectRoot 'frontend'
$LogDir = Join-Path $ProjectRoot '.logs'
$Python = 'C:\Python314\python.exe'

# --- 0. 前置检查 ---
Write-Host '==> [0/5] 前置检查' -ForegroundColor Cyan
if (-not (Test-Path $Python)) { Write-Host "Python 未找到: $Python" -ForegroundColor Red; exit 1 }
if (-not (Test-Path (Join-Path $BackendDir 'app\main.py'))) { Write-Host "后端代码缺失: $BackendDir" -ForegroundColor Red; exit 1 }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# --- 1. Ollama（模型路径 D:\Ollama_Model）---
Write-Host '==> [1/5] 启动 Ollama（模型: D:\Ollama_Model）' -ForegroundColor Cyan
$ollamaProc = Get-Process ollama -ErrorAction SilentlyContinue
if ($ollamaProc) {
    Write-Host '    Ollama 已运行'
} else {
    $env:OLLAMA_MODELS = 'D:\Ollama_Model'
    Start-Process -FilePath 'C:\Users\27660\AppData\Local\Programs\Ollama\ollama.exe' -ArgumentList 'serve' -WindowStyle Hidden
    Write-Host '    Ollama 启动中...'
    Start-Sleep -Seconds 5
}

# --- 2. Neo4j（WSL Docker）---
Write-Host '==> [2/5] 启动 Neo4j（WSL Docker）' -ForegroundColor Cyan
$neoRunning = $false
try {
    $dockerOut = wsl docker ps --format '{{.Names}}' 2>$null
    if ($dockerOut -match 'opskg-neo4j') { $neoRunning = $true }
} catch { }
if ($neoRunning) {
    Write-Host '    Neo4j 容器已运行'
} else {
    wsl docker start opskg-neo4j 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host '    容器不存在，尝试创建...' -ForegroundColor Yellow
        wsl docker run -d --name opskg-neo4j --restart unless-stopped -p 7474:7474 -p 7687:7687 `
            -e NEO4J_AUTH=neo4j/opskg123 `
            -e NEO4J_server_memory_heap_initial__size=256m `
            -e NEO4J_server_memory_heap_max__size=512m `
            -e NEO4J_server_memory_pagecache_size=256m `
            neo4j:5-community 2>$null
    }
    Write-Host '    Neo4j 启动中（等待就绪）...'
    Start-Sleep -Seconds 20
}

# --- 3. 后端（uvicorn :8000）---
Write-Host '==> [3/5] 启动后端（uvicorn :8000）' -ForegroundColor Cyan
$beProc = Get-Process python -ErrorAction SilentlyContinue | Where-Object {
    (Get-CimInstance Win32_Process -Filter "ProcessId=$($_.Id)").CommandLine -match 'uvicorn.*app.main:app'
}
if ($beProc) {
    Write-Host '    后端已运行'
} else {
    Start-Process -FilePath $Python -ArgumentList '-m','uvicorn','app.main:app','--host','0.0.0.0','--port','8000' `
        -WorkingDirectory $BackendDir -WindowStyle Hidden
    Write-Host '    后端启动中...'
    Start-Sleep -Seconds 8
}

# --- 4. 前端（vite :5173，0.0.0.0 外部可访问）---
Write-Host '==> [4/5] 启动前端（vite :5173）' -ForegroundColor Cyan
$feProc = Get-Process node -ErrorAction SilentlyContinue | Where-Object {
    (Get-CimInstance Win32_Process -Filter "ProcessId=$($_.Id)").CommandLine -match 'vite'
}
if ($feProc) {
    Write-Host '    前端已运行'
} else {
    Start-Process -FilePath 'C:\Users\27660\.local\share\TeleAgent\runtimes\node\node.exe' `
        -ArgumentList 'node_modules/vite/bin/vite.js','--host','0.0.0.0','--port','5173' `
        -WorkingDirectory $FrontendDir -WindowStyle Hidden
    Write-Host '    前端启动中...'
    Start-Sleep -Seconds 8
}

# --- 5. 健康检查 ---
Write-Host '==> [5/5] 健康检查' -ForegroundColor Cyan
$healthOk = $false
try {
    $r = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 10
    if ($r.status -eq 'ok') { $healthOk = $true; Write-Host "    后端: $($r.status) (uptime $($r.uptime_seconds)s)" }
} catch { Write-Host '    后端健康检查失败' -ForegroundColor Red }

try {
    Invoke-WebRequest -Uri 'http://127.0.0.1:5173/' -UseBasicParsing -TimeoutSec 10 | Out-Null
    Write-Host '    前端: http://127.0.0.1:5173 可访问'
} catch { Write-Host '    前端健康检查失败' -ForegroundColor Red }

$port7687 = Test-NetConnection -ComputerName 127.0.0.1 -Port 7687 -WarningAction SilentlyContinue
if ($port7687.TcpTestSucceeded) { Write-Host '    Neo4j: bolt://7687 可达' } else { Write-Host '    Neo4j: 7687 不可达' -ForegroundColor Yellow }

Write-Host ''
Write-Host '============================================' -ForegroundColor Green
Write-Host ' OpsKG 环境就绪' -ForegroundColor Green
Write-Host ' 前端: http://127.0.0.1:5173 （本机）' -ForegroundColor Green
Write-Host '       http://<局域网IP>:5173 （外部浏览器）' -ForegroundColor Green
Write-Host ' 后端: http://127.0.0.1:8000' -ForegroundColor Green
Write-Host ' Neo4j: bolt://127.0.0.1:7687 （密码 opskg123）' -ForegroundColor Green
Write-Host ' Ollama: http://127.0.0.1:11434 （qwen3.5:9b）' -ForegroundColor Green
Write-Host '============================================' -ForegroundColor Green
