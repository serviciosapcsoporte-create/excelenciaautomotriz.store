<#
  Lighthouse del pipeline: mide Core Web Vitals reales (movil y escritorio)
  contra el sitio en produccion y deja un JSON normalizado en el run.

  Uso:
      powershell -ExecutionPolicy Bypass -File auditoria\lighthouse.ps1 -Out auditoria\reportes\<run> [-Urls "/","/willard.html"]
#>
param(
    [Parameter(Mandatory = $true)][string]$Out,
    [string[]]$Urls = @("/"),
    [string[]]$Presets = @("mobile", "desktop"),
    [int]$TimeoutSec = 240
)

$ErrorActionPreference = "Stop"
$base = "https://excelenciaautomotriz.store"

$chrome = @(
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $chrome) {
    Write-Warning "No hay Chrome/Edge instalado: se omite Lighthouse."
    exit 0
}
$env:CHROME_PATH = $chrome

function Get-Num($audits, $key, $decimals = 0) {
    if (-not $audits.PSObject.Properties[$key]) { return $null }
    $v = $audits.$key.numericValue
    if ($null -eq $v) { return $null }
    return [math]::Round([double]$v, $decimals)
}

$results = @()
foreach ($url in $Urls) {
    foreach ($preset in $Presets) {
        $slug = ($url.Trim("/") -replace "[^a-zA-Z0-9]+", "-")
        if ([string]::IsNullOrWhiteSpace($slug)) { $slug = "home" }
        $raw = Join-Path $Out ("raw-{0}-{1}.json" -f $slug, $preset)
        $target = "$base$url"
        Write-Host ("[lighthouse] {0} ({1}) ..." -f $target, $preset)

        $lhArgs = @(
            "--yes", "lighthouse", $target,
            "--output=json", "--output-path=$raw",
            "--only-categories=performance,accessibility,best-practices,seo",
            "--quiet", "--chrome-flags=--headless=new --no-sandbox --disable-gpu"
        )
        if ($preset -eq "desktop") { $lhArgs += "--preset=desktop" }
        else { $lhArgs += @("--form-factor=mobile", "--screenEmulation.mobile=true") }

        $started = Get-Date
        $stdout = Join-Path $Out "lighthouse-stdout.log"
        $stderr = Join-Path $Out "lighthouse-stderr.log"
        $argString = ($lhArgs | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join " "
        try {
            $p = Start-Process -FilePath "npx.cmd" -ArgumentList $argString -PassThru -NoNewWindow `
                -RedirectStandardOutput $stdout -RedirectStandardError $stderr
            if (-not $p.WaitForExit($TimeoutSec * 1000)) {
                try { $p.Kill() } catch {}
                Write-Warning ("[lighthouse] timeout en {0} ({1})" -f $target, $preset)
                continue
            }
            $p.Refresh()
            if (-not (Test-Path $raw)) {
                $err = (Get-Content $stderr -Tail 6 -ErrorAction SilentlyContinue) -join " | "
                Write-Warning ("[lighthouse] sin reporte para {0} ({1}) exit={2}: {3}" -f $target, $preset, $p.ExitCode, $err)
                continue
            }
        }
        catch {
            Write-Warning ("[lighthouse] no se pudo ejecutar npx: {0}" -f $_.Exception.Message)
            break
        }

        $json = Get-Content $raw -Raw | ConvertFrom-Json
        $a = $json.audits

        $lcpEl = $null
        try {
            $lcpEl = $a.'largest-contentful-paint-element'.details.items[0].items[0].node.nodeLabel
        }
        catch { $lcpEl = $null }

        $third = 0
        try {
            $third = ($a.'third-party-summary'.details.items | Measure-Object -Property transferSize -Sum).Sum
            if (-not $third) { $third = 0 }
        }
        catch { $third = 0 }

        $opps = @()
        try {
            $opps = @($a.PSObject.Properties |
                ForEach-Object { $_.Value } |
                Where-Object { $_.details -and $_.details.type -eq "opportunity" -and $_.details.overallSavingsMs -gt 80 } |
                Sort-Object { $_.details.overallSavingsMs } -Descending |
                Select-Object -First 8 |
                ForEach-Object { @{ id = $_.id; title = $_.title; savings_ms = [math]::Round($_.details.overallSavingsMs) } })
        }
        catch { $opps = @() }

        $results += [pscustomobject]@{
            url            = $target
            preset         = $preset
            duration_s     = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
            scores         = @{
                performance    = [math]::Round($json.categories.performance.score * 100)
                accessibility  = [math]::Round($json.categories.accessibility.score * 100)
                best_practices = [math]::Round($json.categories.'best-practices'.score * 100)
                seo            = [math]::Round($json.categories.seo.score * 100)
            }
            metrics        = @{
                LCP_ms  = Get-Num $a "largest-contentful-paint"
                CLS     = Get-Num $a "cumulative-layout-shift" 3
                TBT_ms  = Get-Num $a "total-blocking-time"
                INP_ms  = Get-Num $a "interaction-to-next-paint"
                FCP_ms  = Get-Num $a "first-contentful-paint"
                SI_ms   = Get-Num $a "speed-index"
                TTFB_ms = Get-Num $a "server-response-time"
            }
            weight_kb      = [math]::Round(($a.'total-byte-weight'.numericValue / 1024))
            third_party_kb = [math]::Round(($third / 1024))
            lcp_element    = $lcpEl
            opportunities  = $opps
        }
        Remove-Item $raw -Force -ErrorAction SilentlyContinue
        $m = $results[-1]
        Write-Host ("             perf {0} | LCP {1} ms | CLS {2} | TBT {3} ms | peso {4} KB" -f `
                $m.scores.performance, $m.metrics.LCP_ms, $m.metrics.CLS, $m.metrics.TBT_ms, $m.weight_kb)
    }
}

if ($results.Count -eq 0) {
    Write-Warning "Lighthouse no produjo resultados."
    exit 0
}

$jsonPath = Join-Path $Out "lighthouse.json"
$jsonText = ConvertTo-Json -InputObject @($results) -Depth 8
[System.IO.File]::WriteAllText($jsonPath, $jsonText, (New-Object System.Text.UTF8Encoding($false)))
Write-Host ("[lighthouse] {0} mediciones -> {1}" -f $results.Count, $jsonPath)
exit 0
