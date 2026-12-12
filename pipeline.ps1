<#
.SYNOPSIS
    Pipeline de auditoria SEO + performance de excelenciaautomotriz.store.

.DESCRIPTION
    Un solo comando deja un reporte accionable del sitio:
      1. Auditoria estatica  -> on-page, schema, contenido, enlaces, sitemap, assets.
      2. Auditoria live      -> HTTP 200, cabeceras, cache, TLS y deriva repo-vs-produccion.
      3. Lighthouse          -> Core Web Vitals reales (movil y escritorio).
      4. Reporte             -> reporte.html + reporte.md + resumen.json + historial.csv.

    No publica nada ni toca git. Solo lee el repo y consulta el sitio en produccion.

.PARAMETER SkipLive
    No consulta el dominio (sirve para auditar el repo sin red).

.PARAMETER SkipLighthouse
    Omite Lighthouse (mas rapido; no hay CWV reales).

.PARAMETER Pages
    Rutas a medir con Lighthouse. Por defecto solo "/".

.PARAMETER Presets
    mobile, desktop. Por defecto ambos.

.PARAMETER Open
    Abre el reporte HTML al terminar.

.EXAMPLE
    .\pipeline.ps1

.EXAMPLE
    .\pipeline.ps1 -SkipLive -SkipLighthouse        # solo repo, 3 segundos

.EXAMPLE
    .\pipeline.ps1 -Pages "/","/willard.html" -Open
#>
param(
    [switch]$SkipLive,
    [switch]$SkipLighthouse,
    [string[]]$Pages = @("/"),
    [string[]]$Presets = @("mobile", "desktop"),
    [switch]$Open,
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$aud = Join-Path $root "auditoria"

# ---- entorno -------------------------------------------------------------
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$env:PYTHONIOENCODING = "utf-8"

function Find-Python {
    $candidates = @(
        "C:\Users\pc\AppData\Local\Python\bin\python.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe")
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw "No se encontro Python. Instala Python 3.10+ o ajusta Find-Python en pipeline.ps1."
}

$python = Find-Python
$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$run = Join-Path $aud "reportes\$stamp"
New-Item -ItemType Directory -Force -Path $run | Out-Null

function Write-Step($text) {
    if (-not $Quiet) { Write-Host ""; Write-Host "==> $text" -ForegroundColor Cyan }
}

$started = Get-Date
Write-Host "Auditoria SEO + performance · excelenciaautomotriz.store" -ForegroundColor White
Write-Host ("run: {0}" -f $run) -ForegroundColor DarkGray

# ---- 1. estatico + live --------------------------------------------------
$steps = "static"
if (-not $SkipLive) { $steps = "static,live" }

Write-Step "Analizando repo y produccion ($steps)"
$auditArgs = @((Join-Path $aud "audit.py"), "--steps", $steps, "--out", $run)
& $python @auditArgs
$auditCode = $LASTEXITCODE

# ---- 2. lighthouse -------------------------------------------------------
if ($SkipLighthouse) {
    Write-Step "Lighthouse omitido (-SkipLighthouse)"
}
else {
    Write-Step ("Midiendo Core Web Vitals ({0})" -f ($Presets -join ", "))
    try {
        & (Join-Path $aud "lighthouse.ps1") -Out $run -Urls $Pages -Presets $Presets -TimeoutSec 240
    }
    catch {
        Write-Warning ("Lighthouse fallo: {0}" -f $_.Exception.Message)
    }
}

# ---- 3. reporte ----------------------------------------------------------
Write-Step "Generando reporte"
& $python (Join-Path $aud "report.py") --run $run
$reportCode = $LASTEXITCODE

# ---- 4. cierre -----------------------------------------------------------
$summaryPath = Join-Path $run "resumen.json"
if (Test-Path $summaryPath) {
    $sum = Get-Content $summaryPath -Raw | ConvertFrom-Json
    $secs = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    $inv = [System.Globalization.CultureInfo]::InvariantCulture
    Write-Host ""
    Write-Host ("Score {0}/100 · {1} hallazgos · {2}s" -f `
            $sum.score.ToString($inv), $sum.total_findings, $secs) -ForegroundColor Green
    Write-Host ("  Criticos: {0}  Altos: {1}  Medios: {2}  Bajos: {3}" -f `
        [int]$sum.by_severity.critical, [int]$sum.by_severity.high, `
        [int]$sum.by_severity.medium, [int]$sum.by_severity.low)
    if ($lh = Get-Content (Join-Path $run "lighthouse.json") -Raw -ErrorAction SilentlyContinue) {
        $m = ($lh | ConvertFrom-Json)[0]
        if ($m) {
            Write-Host ("  Lighthouse {0}: perf {1} · LCP {2} ms · CLS {3} · TBT {4} ms · {5} KB" -f `
                    $m.preset, $m.scores.performance, $m.metrics.LCP_ms,
                    $m.metrics.CLS.ToString($inv), $m.metrics.TBT_ms, $m.weight_kb)
        }
    }
    Write-Host ("  Reporte: {0}" -f (Join-Path $run "reporte.html")) -ForegroundColor DarkGray
    Write-Host ("  Ultimo:  {0}" -f (Join-Path $aud "reporte.html")) -ForegroundColor DarkGray

    if ($Open) { Start-Process (Join-Path $run "reporte.html") }
}

# exit 1 si hay criticos (util para encadenar con un deploy)
if ($auditCode -eq 1 -or $reportCode -ne 0) { exit 1 }
exit 0
