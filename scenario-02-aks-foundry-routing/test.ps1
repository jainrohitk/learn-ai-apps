param(
    [string]$Context = 'aks-ai-scenario-2',
    [string]$Namespace = 'ai-lab',
    [int]$LocalPort = 8085
)

$ErrorActionPreference = 'Stop'

$pf = Start-Process -FilePath kubectl -ArgumentList '--context', $Context, '-n', $Namespace, 'port-forward', '--address', '127.0.0.1', 'service/ai-assistant', "${LocalPort}:8080" -PassThru -WindowStyle Hidden
try {
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$LocalPort/health" -TimeoutSec 2
            if ($health.status -eq 'ok') { $ready = $true; break }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw 'Port-forward to ai-assistant did not become ready' }

    Write-Host '1. Testing simple prompt...'
    $simple = Invoke-RestMethod -Uri "http://127.0.0.1:$LocalPort/ask" -Method Post -ContentType 'application/json' -Body '{"prompt":"What is 2+2? Answer in one short sentence."}' -TimeoutSec 60
    if ($simple.requested_alias -ne 'auto') { throw "Expected requested_alias=auto, got $($simple.requested_alias)" }
    if ($simple.model -notmatch 'gpt-5\.4-nano') { throw "Expected simple prompt to route to gpt-5.4-nano, got $($simple.model)" }
    Write-Host "   OK: model=$($simple.model) request_id=$($simple.request_id)"

    Write-Host '2. Testing complex prompt...'
    $complex = Invoke-RestMethod -Uri "http://127.0.0.1:$LocalPort/ask" -Method Post -ContentType 'application/json' -Body '{"prompt":"Compare Azure Network Policy vs Cilium for enforcing egress isolation between an app pod and an LLM gateway in AKS, including failure modes, eBPF datapath differences, and operational trade-offs."}' -TimeoutSec 60
    if ($complex.requested_alias -ne 'auto') { throw "Expected requested_alias=auto, got $($complex.requested_alias)" }
    if ($complex.model -notmatch 'gpt-4o') { throw "Expected complex prompt to route to gpt-4o, got $($complex.model)" }
    Write-Host "   OK: model=$($complex.model) request_id=$($complex.request_id)"

    Write-Host '3. Testing NetworkPolicy blocks direct App -> Foundry egress...'
    $appPod = & kubectl --context $Context -n $Namespace get pod -l app=ai-assistant -o jsonpath='{.items[0].metadata.name}'
    if ($LASTEXITCODE -ne 0 -or -not $appPod) { throw 'Could not find ai-assistant pod' }
    $null = & kubectl --context $Context -n $Namespace exec $appPod -- python -c "import urllib.request; urllib.request.urlopen('https://azure-ai-foundry-rkj.openai.azure.com/', timeout=5)" 2>&1
    if ($LASTEXITCODE -eq 0) { throw 'Expected direct App -> Foundry egress to be blocked by NetworkPolicy' }
    Write-Host '   OK: direct Foundry egress blocked'

    Write-Host 'All Scenario 2 checks passed.'
} finally {
    if ($pf -and -not $pf.HasExited) {
        Stop-Process -Id $pf.Id -Force
    }
}
