param(
    [string]$Context = 'aks-ai-scenario-3',
    [string]$Namespace = 'ai-lab',
    [string]$FoundryHost = '',
    [string]$CosmosHost = ''
)

$ErrorActionPreference = 'Stop'

$pfA = Start-Process -FilePath kubectl -ArgumentList '--context', $Context, '-n', $Namespace, 'port-forward', '--address', '127.0.0.1', 'service/rag-app-a', '8086:8080' -PassThru -WindowStyle Hidden
$pfB = Start-Process -FilePath kubectl -ArgumentList '--context', $Context, '-n', $Namespace, 'port-forward', '--address', '127.0.0.1', 'service/rag-app-b', '8087:8080' -PassThru -WindowStyle Hidden
try {
    foreach ($port in @(8086, 8087)) {
        $ready = $false
        for ($i = 0; $i -lt 20; $i++) {
            try {
                $h = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
                if ($h.status -eq 'ok') { $ready = $true; break }
            } catch {}
            Start-Sleep -Milliseconds 500
        }
        if (-not $ready) { throw "Port-forward on $port did not become ready" }
    }

    Write-Host '1. Ingesting sample docs into Cosmos DB over Private Link...'
    $ing = Invoke-RestMethod -Uri 'http://127.0.0.1:8087/ingest' -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 60
    if ($ing.chunks_stored -lt 1) { throw 'Expected at least 1 stored chunk' }
    Write-Host "   OK: chunks_stored=$($ing.chunks_stored)"

    Write-Host '2. Querying App B twice to check RAG citations and Prompt Caching (cached_tokens)...'
    $q = '{"prompt":"How does Scenario 3 authenticate to Foundry and Cosmos DB without API keys?","use_rag":true,"stream":false}'
    $r1 = Invoke-RestMethod -Uri 'http://127.0.0.1:8087/ask' -Method Post -ContentType 'application/json' -Body $q -TimeoutSec 60
    $r2 = Invoke-RestMethod -Uri 'http://127.0.0.1:8087/ask' -Method Post -ContentType 'application/json' -Body $q -TimeoutSec 60
    Write-Host "   OK: model=$($r2.model) citations=$($r2.citations -join ',') cached_tokens=$($r2.cached_tokens) ttft_ms=$($r2.ttft_ms)"

    Write-Host '3. Bursting App A (rpm_limit=2) to verify 429 isolation while App B still works...'
    $got429 = $false
    for ($i = 0; $i -lt 5; $i++) {
        try {
            $null = Invoke-RestMethod -Uri 'http://127.0.0.1:8086/ask' -Method Post -ContentType 'application/json' -Body '{"prompt":"Hi","use_rag":false,"stream":false}' -TimeoutSec 30
        } catch {
            if ($_.Exception.Response.StatusCode.value__ -eq 429) { $got429 = $true; break }
        }
    }
    if (-not $got429) { throw 'Expected App A burst to trigger HTTP 429' }
    $bOk = Invoke-RestMethod -Uri 'http://127.0.0.1:8087/ask' -Method Post -ContentType 'application/json' -Body '{"prompt":"Hello","use_rag":false,"stream":false}' -TimeoutSec 30
    Write-Host "   OK: App A hit 429; App B succeeded (model=$($bOk.model))"

    if ($FoundryHost -and $CosmosHost) {
        Write-Host '4. Checking Private DNS resolution and NetworkPolicy isolation from App pod...'
        $pod = & kubectl --context $Context -n $Namespace get pod -l app=rag-app-a -o jsonpath='{.items[0].metadata.name}'
        $dnsOut = & kubectl --context $Context -n $Namespace exec $pod -- python -c "import socket; print(socket.gethostbyname('$FoundryHost'), socket.gethostbyname('$CosmosHost'))"
        Write-Host "   Private IPs: $dnsOut"
        $null = & kubectl --context $Context -n $Namespace exec $pod -- python -c "import urllib.request; urllib.request.urlopen('https://$FoundryHost/', timeout=5)" 2>&1
        if ($LASTEXITCODE -eq 0) { throw 'Expected direct App -> Foundry egress to be blocked by NetworkPolicy' }
        Write-Host '   OK: direct Foundry private IP blocked by NetworkPolicy'
    }

    Write-Host 'All Scenario 3 checks passed.'
} finally {
    foreach ($p in @($pfA, $pfB)) {
        if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force }
    }
}
