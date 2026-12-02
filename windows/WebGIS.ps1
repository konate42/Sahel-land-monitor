param(
    [Parameter(Mandatory=$true)][ValidateSet("Start","Stop")][string]$Action,
    [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$project = Split-Path $PSScriptRoot -Parent
$state = Join-Path $project "data"
$url = "http://127.0.0.1:8092/"
$service = Join-Path $PSScriptRoot "webgis-service.py"
$stopFile = Join-Path $state "stop.request"

function Test-WebGIS {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "${url}livez" -TimeoutSec 2
        return $response.StatusCode -eq 200 -and ($response.Content | ConvertFrom-Json).service -eq "sahel-geodegradation-windows"
    } catch { return $false }
}

if ($Action -eq "Stop") {
    if (-not (Test-WebGIS)) { Write-Host "Sahel GeoDegradation est arrêté."; exit 0 }
    New-Item -Path $stopFile -ItemType File -Force | Out-Null
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if (-not (Test-Path -LiteralPath $stopFile)) {
            Write-Host "Sahel GeoDegradation est arrêté."
            exit 0
        }
        Start-Sleep -Milliseconds 500
    }
    throw "Arrêt demandé. Le moteur termine son opération en cours. Consulter data\logs."
}

if (Test-WebGIS) {
    if (-not $NoBrowser) { Start-Process $url }
    Write-Host $url
    exit 0
}

$python = Join-Path $project ".venv\Scripts\python.exe"
$env:PYTHONPATH = $project
if (-not (Test-Path -LiteralPath $python)) {
    $python = Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"
    if (-not (Test-Path -LiteralPath $python)) {
        $python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    }
    $existing = [IO.Path]::GetFullPath((Join-Path $project "..\..\work\deps"))
    if (Test-Path -LiteralPath (Join-Path $existing "fastapi")) {
        $env:PYTHONPATH = "$project;$existing"
    }
}
if (-not $python -or -not (Test-Path -LiteralPath $python)) { throw "Python 3.11 est introuvable." }
$env:SAHELGEO_DATA = $state
$env:SAHELGEO_WINDOWS_LAUNCHER = "1"
$env:SAHELGEO_OFFLINE = "0"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUTF8 = "1"
$proj = & $python -c "from rasterio._env import PROJDataFinder; print(PROJDataFinder().search_wheel() or '')"
if ($LASTEXITCODE -ne 0) { throw "Installer les dépendances de requirements.txt dans l’environnement Python 3.11." }
if ($proj) { $env:PROJ_DATA = $proj; $env:PROJ_LIB = $proj }
$logs = Join-Path $state "logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$tag = Get-Date -Format "yyyyMMdd-HHmmss-fff"
$outLog = Join-Path $logs "$tag.out.log"
$errLog = Join-Path $logs "$tag.err.log"
$process = Start-Process -FilePath $python -ArgumentList ('"{0}"' -f $service) -WorkingDirectory $project -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    if (Test-WebGIS) {
        if (-not $NoBrowser) { Start-Process $url }
        Write-Host $url
        exit 0
    }
    if ($process.HasExited) { break }
    Start-Sleep -Milliseconds 500
}
throw "Impossible de démarrer le WebGIS. Journal : $errLog"

