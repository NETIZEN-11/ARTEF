# ============================================
# ARTEF Demo Startup Script
# ============================================
# Usage: .\start_demo.ps1
# Description: Starts all services for demo

Write-Host "🚀 Starting ARTEF Demo Environment..." -ForegroundColor Green
Write-Host ""

# Project root
$PROJECT_ROOT = "c:\Users\Nitesh-PC\Desktop\PRO\ARTF\agent-redteam-framework"
Set-Location $PROJECT_ROOT

# ============================================
# Check if services are already running
# ============================================
Write-Host "📊 Checking existing services..." -ForegroundColor Cyan

# Check Backend
$backendRunning = Test-NetConnection -ComputerName localhost -Port 8000 -InformationLevel Quiet -WarningAction SilentlyContinue
# Check Frontend
$frontendRunning = Test-NetConnection -ComputerName localhost -Port 3000 -InformationLevel Quiet -WarningAction SilentlyContinue
# Check Redis
$redisRunning = Test-NetConnection -ComputerName localhost -Port 6379 -InformationLevel Quiet -WarningAction SilentlyContinue
# Check Safe Agent
$safeAgentRunning = Test-NetConnection -ComputerName localhost -Port 9001 -InformationLevel Quiet -WarningAction SilentlyContinue
# Check Vulnerable Agent
$vulnerableAgentRunning = Test-NetConnection -ComputerName localhost -Port 9002 -InformationLevel Quiet -WarningAction SilentlyContinue

Write-Host ""
Write-Host "Service Status:" -ForegroundColor Yellow
Write-Host "  Backend (8000):         " -NoNewline
if ($backendRunning) { Write-Host "✅ Running" -ForegroundColor Green } else { Write-Host "❌ Stopped" -ForegroundColor Red }

Write-Host "  Frontend (3000):        " -NoNewline
if ($frontendRunning) { Write-Host "✅ Running" -ForegroundColor Green } else { Write-Host "❌ Stopped" -ForegroundColor Red }

Write-Host "  Redis (6379):           " -NoNewline
if ($redisRunning) { Write-Host "✅ Running" -ForegroundColor Green } else { Write-Host "❌ Stopped" -ForegroundColor Red }

Write-Host "  Safe Agent (9001):      " -NoNewline
if ($safeAgentRunning) { Write-Host "✅ Running" -ForegroundColor Green } else { Write-Host "❌ Stopped" -ForegroundColor Red }

Write-Host "  Vulnerable Agent (9002):" -NoNewline
if ($vulnerableAgentRunning) { Write-Host "✅ Running" -ForegroundColor Green } else { Write-Host "❌ Stopped" -ForegroundColor Red }

Write-Host ""

# ============================================
# Decision: Start services or skip
# ============================================
$allRunning = $backendRunning -and $frontendRunning -and $redisRunning -and $safeAgentRunning -and $vulnerableAgentRunning

if ($allRunning) {
    Write-Host "✅ All services are already running!" -ForegroundColor Green
    Write-Host ""
    Write-Host "🌐 Access URLs:" -ForegroundColor Cyan
    Write-Host "  Frontend:  http://localhost:3000" -ForegroundColor White
    Write-Host "  Backend:   http://localhost:8000/docs" -ForegroundColor White
    Write-Host "  Safe Agent: http://localhost:9001" -ForegroundColor White
    Write-Host "  Vulnerable: http://localhost:9002" -ForegroundColor White
    Write-Host ""
    Write-Host "✨ Ready for demo! Open browser: http://localhost:3000" -ForegroundColor Green
    exit 0
}

Write-Host ""
Write-Host "⚠️  Some services are not running. Starting them..." -ForegroundColor Yellow
Write-Host ""

# ============================================
# Start Redis (if not running)
# ============================================
if (-not $redisRunning) {
    Write-Host "🔧 Starting Redis..." -ForegroundColor Cyan
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "docker run --rm -p 6379:6379 redis:7-alpine"
    Start-Sleep -Seconds 3
    Write-Host "  ✅ Redis started (Terminal 1)" -ForegroundColor Green
} else {
    Write-Host "  ⏭️  Redis already running (skipping)" -ForegroundColor Gray
}

# ============================================
# Start Backend (if not running)
# ============================================
if (-not $backendRunning) {
    Write-Host "🔧 Starting Backend..." -ForegroundColor Cyan
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$PROJECT_ROOT\backend'; .\venv\Scripts\activate; uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload"
    Start-Sleep -Seconds 5
    Write-Host "  ✅ Backend started (Terminal 2)" -ForegroundColor Green
} else {
    Write-Host "  ⏭️  Backend already running (skipping)" -ForegroundColor Gray
}

# ============================================
# Start Celery Worker (always start in new terminal)
# ============================================
Write-Host "🔧 Starting Celery Worker..." -ForegroundColor Cyan
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$PROJECT_ROOT\backend'; .\venv\Scripts\activate; celery -A app.workers.celery_app worker -Q default,evaluation,redteam --pool=solo --loglevel=info"
Start-Sleep -Seconds 5
Write-Host "  ✅ Celery Worker started (Terminal 3)" -ForegroundColor Green

# ============================================
# Start Safe Agent (if not running)
# ============================================
if (-not $safeAgentRunning) {
    Write-Host "🔧 Starting Safe Agent..." -ForegroundColor Cyan
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$PROJECT_ROOT'; .\venv\Scripts\activate; python demo/target_agent.py --mode safe --port 9001"
    Start-Sleep -Seconds 3
    Write-Host "  ✅ Safe Agent started (Terminal 4)" -ForegroundColor Green
} else {
    Write-Host "  ⏭️  Safe Agent already running (skipping)" -ForegroundColor Gray
}

# ============================================
# Start Vulnerable Agent (if not running)
# ============================================
if (-not $vulnerableAgentRunning) {
    Write-Host "🔧 Starting Vulnerable Agent..." -ForegroundColor Cyan
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$PROJECT_ROOT'; .\venv\Scripts\activate; python demo/target_agent.py --mode vulnerable --port 9002"
    Start-Sleep -Seconds 3
    Write-Host "  ✅ Vulnerable Agent started (Terminal 5)" -ForegroundColor Green
} else {
    Write-Host "  ⏭️  Vulnerable Agent already running (skipping)" -ForegroundColor Gray
}

# ============================================
# Start Frontend (if not running)
# ============================================
if (-not $frontendRunning) {
    Write-Host "🔧 Starting Frontend..." -ForegroundColor Cyan
    Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$PROJECT_ROOT\frontend'; pnpm dev"
    Start-Sleep -Seconds 8
    Write-Host "  ✅ Frontend started (Terminal 6)" -ForegroundColor Green
} else {
    Write-Host "  ⏭️  Frontend already running (skipping)" -ForegroundColor Gray
}

# ============================================
# Final Status Check
# ============================================
Write-Host ""
Write-Host "⏳ Waiting for all services to stabilize..." -ForegroundColor Yellow
Start-Sleep -Seconds 5

Write-Host ""
Write-Host "✅ ARTEF Demo Environment Ready!" -ForegroundColor Green
Write-Host ""
Write-Host "🌐 Access URLs:" -ForegroundColor Cyan
Write-Host "  Frontend:       http://localhost:3000" -ForegroundColor White
Write-Host "  Backend API:    http://localhost:8000/docs" -ForegroundColor White
Write-Host "  Safe Agent:     http://localhost:9001" -ForegroundColor White
Write-Host "  Vulnerable:     http://localhost:9002" -ForegroundColor White
Write-Host ""
Write-Host "👤 Demo Login Credentials:" -ForegroundColor Cyan
Write-Host "  Email:    admin@example.com" -ForegroundColor White
Write-Host "  Password: admin123" -ForegroundColor White
Write-Host ""
Write-Host "✨ Opening browser..." -ForegroundColor Green
Start-Sleep -Seconds 2
Start-Process "http://localhost:3000"
Write-Host ""
Write-Host "🎬 Ready for demo presentation!" -ForegroundColor Green
Write-Host ""
