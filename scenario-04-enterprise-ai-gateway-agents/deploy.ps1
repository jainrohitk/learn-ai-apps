<#
.SYNOPSIS
1-click deployment for Scenario 4:
100% In-Cluster Enterprise AI Platform on AKS + Istio Add-on + Open-Weight Models (vLLM/TEI) +
pgvector + In-Cluster Guardrails + MCP + A2A Agents + OTel/Jaeger/Prometheus/Grafana.
#>
param(
    [string]$ResourceGroup = 'rg-ai-scenario-4',
    [string]$Location = 'eastus',
    [string]$AksName = 'aks-ai-scenario-4',
    [string]$AcrName = ''
)

$ErrorActionPreference = 'Stop'
$namespace = 'ai-lab'

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable failed with exit code $LASTEXITCODE"
    }
}

function Invoke-AzValue {
    param([string[]]$Arguments)
    $out = & az @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "az $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
    return ($out | Out-String).Trim()
}

function New-RandomSecret {
    param([string]$Prefix = '')
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    return $Prefix + ([Convert]::ToBase64String($bytes) -replace '[+/=]', '')
}

$subscriptionId = Invoke-AzValue @('account', 'show', '--query', 'id', '-o', 'tsv')
Invoke-Checked kubectl @('version', '--client')

$suffix = ($subscriptionId -replace '-', '').Substring(0, 6).ToLowerInvariant()
if (-not $AcrName) { $AcrName = "acrais4$suffix" }
$acrLogin = "$AcrName.azurecr.io"

$rgExists = Invoke-AzValue @('group', 'exists', '--name', $ResourceGroup)
if ($rgExists -ne 'true') {
    Invoke-Checked az @('group', 'create', '--name', $ResourceGroup, '--location', $Location, '-o', 'none')
}

# 1. ACR + Build 3 service images
$acrCheck = & az acr show --name $AcrName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $acrCheck) {
    Invoke-Checked az @('acr', 'create', '--name', $AcrName, '--resource-group', $ResourceGroup, '--sku', 'Basic', '--location', $Location, '-o', 'none')
}

$servicesDir = Join-Path $PSScriptRoot 'services'
Invoke-Checked az @('acr', 'build', '--no-logs', '--registry', $AcrName, '--image', 'ai-s4-guardrail:1', (Join-Path $servicesDir 'guardrail'))
Invoke-Checked az @('acr', 'build', '--no-logs', '--registry', $AcrName, '--image', 'ai-s4-mcp:1', (Join-Path $servicesDir 'mcp-server'))
Invoke-Checked az @('acr', 'build', '--no-logs', '--registry', $AcrName, '--image', 'ai-s4-agents:2', (Join-Path $servicesDir 'agents'))

# 2. AKS Cluster with Istio Service Mesh Add-on + User & Model Node Pools
$aksCheck = & az aks show --name $AksName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $aksCheck) {
    Invoke-Checked az @(
        'aks', 'create',
        '--resource-group', $ResourceGroup,
        '--name', $AksName,
        '--location', $Location,
        '--node-count', '2',
        '--node-vm-size', 'Standard_D2s_v3',
        '--network-plugin', 'azure',
        '--network-policy', 'azure',
        '--enable-asm',
        '--attach-acr', $AcrName,
        '--generate-ssh-keys',
        '-o', 'none'
    )
}

$userPoolCheck = & az aks nodepool show --cluster-name $AksName --resource-group $ResourceGroup --name 'userpool' --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $userPoolCheck) {
    Invoke-Checked az @('aks', 'nodepool', 'add', '--cluster-name', $AksName, '--resource-group', $ResourceGroup, '--name', 'userpool', '--mode', 'User', '--node-count', '2', '--node-vm-size', 'Standard_D2s_v3', '-o', 'none')
}

$modelPoolCheck = & az aks nodepool show --cluster-name $AksName --resource-group $ResourceGroup --name 'modelpool' --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $modelPoolCheck) {
    Invoke-Checked az @('aks', 'nodepool', 'add', '--cluster-name', $AksName, '--resource-group', $ResourceGroup, '--name', 'modelpool', '--mode', 'User', '--node-count', '1', '--node-vm-size', 'Standard_D8s_v3', '--node-taints', 'sku=model:NoSchedule', '-o', 'none')
}

$ingGw = & az aks show --name $AksName --resource-group $ResourceGroup --query 'serviceMeshProfile.istio.components.ingressGateways[?enabled==`true`].mode' -o tsv 2>$null
if (-not $ingGw) {
    Invoke-Checked az @('aks', 'mesh', 'enable-ingress-gateway', '--resource-group', $ResourceGroup, '--name', $AksName, '--ingress-gateway-type', 'External', '-o', 'none')
}

$istioRev = Invoke-AzValue @('aks', 'show', '--name', $AksName, '--resource-group', $ResourceGroup, '--query', 'serviceMeshProfile.istio.revisions[0]', '-o', 'tsv')
Invoke-Checked az @('aks', 'get-credentials', '--resource-group', $ResourceGroup, '--name', $AksName, '--overwrite-existing')

# 3. Namespace + TLS Cert for Istio Ingress Gateway
$k8sDir = Join-Path $PSScriptRoot 'k8s'
$nsYaml = (Get-Content -LiteralPath (Join-Path $k8sDir '00-namespace.yaml') -Raw) -replace 'asm-1-24', $istioRev
$nsYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply namespace' }

$tlsCheck = & kubectl --context $AksName -n aks-istio-ingress get secret ai-platform-tls -o name 2>$null
if ($LASTEXITCODE -ne 0 -or -not $tlsCheck) {
    $certFile = Join-Path $env:TEMP 'ai-s4-tls.crt'
    $keyFile = Join-Path $env:TEMP 'ai-s4-tls.key'
    $pyCert = @"
from datetime import datetime, timedelta, timezone
import ipaddress, pathlib
# Generate self-signed cert using openssl CLI if available; fallback handled below
"@
    if (Get-Command openssl -ErrorAction SilentlyContinue) {
        & openssl req -x509 -nodes -days 365 -newkey rsa:2048 -keyout $keyFile -out $certFile -subj "/CN=ai-platform.local" 2>$null
        & kubectl --context $AksName -n aks-istio-ingress create secret tls ai-platform-tls --cert=$certFile --key=$keyFile --dry-run=client -o yaml | & kubectl --context $AksName apply -f -
        Remove-Item -LiteralPath $certFile, $keyFile -Force -ErrorAction SilentlyContinue
    }
}

# 4. Secrets + pgvector + Redis + Observability + Models
$pgPass = New-RandomSecret
$masterKey = New-RandomSecret -Prefix 'sk-'
$dbUrl = "postgresql://litellm:${pgPass}@postgres:5432/litellm"

(& kubectl --context $AksName -n $namespace create secret generic litellm-db-secret `
    --from-literal="postgres-password=$pgPass" `
    --from-literal="litellm-master-key=$masterKey" `
    --from-literal="database-url=$dbUrl" `
    --dry-run=client -o yaml) | & kubectl --context $AksName apply -f -

foreach ($file in @('postgres-pgvector.yaml', 'redis.yaml', 'observability.yaml', 'models.yaml')) {
    Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir $file))
}

Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', 'deployment/postgres', '--timeout=5m')
Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', 'deployment/redis', '--timeout=5m')

# 5. LiteLLM + Teams + Virtual Keys
Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'litellm-config.yaml'))
Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'litellm.yaml'))
Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', 'deployment/litellm', '--timeout=10m')

$pf = Start-Process -FilePath kubectl -ArgumentList '--context', $AksName, '-n', $namespace, 'port-forward', '--address', '127.0.0.1', 'service/litellm', '4098:4000' -PassThru -WindowStyle Hidden
try {
    $ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        try {
            $null = Invoke-RestMethod -Uri 'http://127.0.0.1:4098/health/liveliness' -TimeoutSec 2
            $ready = $true; break
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw 'LiteLLM port-forward did not become ready' }

    $hdr = @{ Authorization = "Bearer $masterKey" }
    $teamA = Invoke-RestMethod -Uri 'http://127.0.0.1:4098/team/new' -Method Post -Headers $hdr -ContentType 'application/json' -Body '{"team_alias":"team-platform","max_budget":20.0,"budget_duration":"30d","models":["auto","routed","fast","capable","embed"]}'
    $teamB = Invoke-RestMethod -Uri 'http://127.0.0.1:4098/team/new' -Method Post -Headers $hdr -ContentType 'application/json' -Body '{"team_alias":"team-research","max_budget":5.0,"budget_duration":"30d","models":["auto","routed","fast","capable","embed"]}'

    $keyA = Invoke-RestMethod -Uri 'http://127.0.0.1:4098/key/generate' -Method Post -Headers $hdr -ContentType 'application/json' -Body "{`"key_alias`":`"planner-agent`",`"team_id`":`"$($teamA.team_id)`",`"rpm_limit`":30,`"max_budget`":20.0,`"models`":[`"auto`",`"routed`",`"fast`",`"capable`",`"embed`"]}"
    $keyB = Invoke-RestMethod -Uri 'http://127.0.0.1:4098/key/generate' -Method Post -Headers $hdr -ContentType 'application/json' -Body "{`"key_alias`":`"specialist-agent`",`"team_id`":`"$($teamB.team_id)`",`"rpm_limit`":20,`"max_budget`":5.0,`"models`":[`"auto`",`"routed`",`"fast`",`"capable`",`"embed`"]}"

    (& kubectl --context $AksName -n $namespace create secret generic team-a-key-secret --from-literal="api-key=$($keyA.key)" --dry-run=client -o yaml) | & kubectl --context $AksName apply -f -
    (& kubectl --context $AksName -n $namespace create secret generic team-b-key-secret --from-literal="api-key=$($keyB.key)" --dry-run=client -o yaml) | & kubectl --context $AksName apply -f -
} finally {
    if ($pf -and -not $pf.HasExited) { Stop-Process -Id $pf.Id -Force }
}

# 6. Deploy Guardrail + MCP + Agents + Istio Gateway/Policies
$svcYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'services.yaml') -Raw) -replace 'ACR_PLACEHOLDER', $acrLogin
$svcYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply services.yaml' }

Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'istio-gateway.yaml'))

foreach ($dep in @('guardrail', 'mcp-server', 'planner-agent', 'specialist-agent', 'otel-collector', 'jaeger', 'prometheus', 'grafana', 'tei-embed', 'vllm-fast', 'vllm-capable')) {
    Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', "deployment/$dep", '--timeout=20m')
}

$gwIp = & kubectl --context $AksName -n aks-istio-ingress get svc aks-istio-ingressgateway-external -o jsonpath='{.status.loadBalancer.ingress[0].ip}'
Write-Host "Ready! Istio Ingress Gateway IP: $gwIp"
Write-Host "  Planner UI: http://$gwIp/"
Write-Host "  Grafana:    http://$gwIp/grafana/"
Write-Host "  Jaeger:     http://$gwIp/jaeger/"
Write-Host "  LiteLLM UI: http://$gwIp/litellm/ui"
Write-Host 'Run .\test.ps1 next.'
