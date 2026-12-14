<#
.SYNOPSIS
End-to-end 1-click deployment for Scenario 3:
Private VNet + Private Endpoints (Foundry + Cosmos DB) + Keyless Workload Identity +
Stateful LiteLLM (PostgreSQL virtual keys) + RAG Apps + NetworkPolicies.
#>
param(
    [string]$ResourceGroup = 'rg-ai-scenario-3',
    [string]$Location = 'eastus',
    [string]$SecondaryLocation = 'swedencentral',
    [string]$VnetName = 'vnet-ai-scenario-3',
    [string]$AksName = 'aks-ai-scenario-3',
    [string]$AcrName = '',
    [string]$FoundryName = '',
    [string]$FoundryResourceGroup = '',
    [string]$SecondaryFoundryName = '',
    [string]$SecondaryFoundryResourceGroup = '',
    [string]$CosmosName = '',
    [string]$CosmosLocation = 'eastus2',
    [string]$FastModel = 'gpt-5.4-nano',
    [string]$FastModelVersion = '2026-03-17',
    [int]$FastCapacity = 50,
    [string]$CapableModel = 'gpt-4o',
    [string]$CapableModelVersion = '2024-11-20',
    [int]$CapableCapacity = 50,
    [string]$EmbedModel = 'text-embedding-3-small',
    [string]$EmbedModelVersion = '1',
    [int]$EmbedCapacity = 50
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
if (-not $AcrName) { $AcrName = "acrais3$suffix" }
if (-not $FoundryName) { $FoundryName = "foundry-ais3-$suffix" }
if (-not $FoundryResourceGroup) { $FoundryResourceGroup = $ResourceGroup }
if (-not $SecondaryFoundryName) { $SecondaryFoundryName = "foundry-ais3-$suffix-sec" }
if (-not $SecondaryFoundryResourceGroup) { $SecondaryFoundryResourceGroup = $ResourceGroup }
if (-not $CosmosName) { $CosmosName = "cosmos-ais3-$suffix" }
$appImage = "$AcrName.azurecr.io/ai-scenario-3-app:1"

$rgExists = Invoke-AzValue @('group', 'exists', '--name', $ResourceGroup)
if ($rgExists -ne 'true') {
    Invoke-Checked az @('group', 'create', '--name', $ResourceGroup, '--location', $Location, '-o', 'none')
}

# 1. VNet + Subnets + Private DNS Zones
$vnetCheck = & az network vnet show --name $VnetName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $vnetCheck) {
    Invoke-Checked az @('network', 'vnet', 'create', '--name', $VnetName, '--resource-group', $ResourceGroup, '--location', $Location, '--address-prefixes', '10.20.0.0/16', '--subnet-name', 'snet-aks', '--subnet-prefixes', '10.20.0.0/23', '-o', 'none')
    Invoke-Checked az @('network', 'vnet', 'subnet', 'create', '--name', 'snet-pe-cosmos', '--resource-group', $ResourceGroup, '--vnet-name', $VnetName, '--address-prefixes', '10.20.2.0/28', '--disable-private-endpoint-network-policies', 'true', '-o', 'none')
    Invoke-Checked az @('network', 'vnet', 'subnet', 'create', '--name', 'snet-pe-foundry', '--resource-group', $ResourceGroup, '--vnet-name', $VnetName, '--address-prefixes', '10.20.2.16/28', '--disable-private-endpoint-network-policies', 'true', '-o', 'none')
}

$aksSubnetId = Invoke-AzValue @('network', 'vnet', 'subnet', 'show', '--name', 'snet-aks', '--vnet-name', $VnetName, '--resource-group', $ResourceGroup, '--query', 'id', '-o', 'tsv')
$cosmosPeSubnetId = Invoke-AzValue @('network', 'vnet', 'subnet', 'show', '--name', 'snet-pe-cosmos', '--vnet-name', $VnetName, '--resource-group', $ResourceGroup, '--query', 'id', '-o', 'tsv')
$foundryPeSubnetId = Invoke-AzValue @('network', 'vnet', 'subnet', 'show', '--name', 'snet-pe-foundry', '--vnet-name', $VnetName, '--resource-group', $ResourceGroup, '--query', 'id', '-o', 'tsv')

foreach ($zone in @('privatelink.openai.azure.com', 'privatelink.cognitiveservices.azure.com', 'privatelink.documents.azure.com')) {
    $zCheck = & az network private-dns zone show --name $zone --resource-group $ResourceGroup --query name -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $zCheck) {
        Invoke-Checked az @('network', 'private-dns', 'zone', 'create', '--name', $zone, '--resource-group', $ResourceGroup, '-o', 'none')
    }
    $linkName = 'link-' + ($zone -replace '\.', '-')
    $lCheck = & az network private-dns link vnet show --name $linkName --zone-name $zone --resource-group $ResourceGroup --query name -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $lCheck) {
        Invoke-Checked az @('network', 'private-dns', 'link', 'vnet', 'create', '--name', $linkName, '--zone-name', $zone, '--resource-group', $ResourceGroup, '--virtual-network', $VnetName, '--registration-enabled', 'false', '-o', 'none')
    }
}

# 2. Multi-Region AI Foundry (eastus + secondary) + Models + Private Endpoints in eastus VNet
$foundryTargets = @(
    @{ name = $FoundryName; rg = $FoundryResourceGroup; loc = $Location; pe = 'pe-foundry-s3'; conn = 'conn-foundry-s3'; dzg = 'dzg-foundry' },
    @{ name = $SecondaryFoundryName; rg = $SecondaryFoundryResourceGroup; loc = $SecondaryLocation; pe = 'pe-foundry-s3-sec'; conn = 'conn-foundry-s3-sec'; dzg = 'dzg-foundry-sec' }
)
$foundryIds = @()
foreach ($ft in $foundryTargets) {
    $fCheck = & az cognitiveservices account show --name $ft.name --resource-group $ft.rg --query name -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $fCheck) {
        Invoke-Checked az @('cognitiveservices', 'account', 'create', '--name', $ft.name, '--resource-group', $ft.rg, '--location', $ft.loc, '--kind', 'AIServices', '--sku', 'S0', '--custom-domain', $ft.name, '--yes', '-o', 'none')
    }
    $fId = Invoke-AzValue @('cognitiveservices', 'account', 'show', '--name', $ft.name, '--resource-group', $ft.rg, '--query', 'id', '-o', 'tsv')
    $foundryIds += $fId

    foreach ($dep in @(
        @{ name = $FastModel; model = $FastModel; version = $FastModelVersion; capacity = $FastCapacity },
        @{ name = $CapableModel; model = $CapableModel; version = $CapableModelVersion; capacity = $CapableCapacity },
        @{ name = $EmbedModel; model = $EmbedModel; version = $EmbedModelVersion; capacity = $EmbedCapacity }
    )) {
        $depCheck = & az cognitiveservices account deployment show --name $ft.name --resource-group $ft.rg --deployment-name $dep.name --query name -o tsv 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $depCheck) {
            Invoke-Checked az @('cognitiveservices', 'account', 'deployment', 'create', '--name', $ft.name, '--resource-group', $ft.rg, '--deployment-name', $dep.name, '--model-name', $dep.model, '--model-version', $dep.version, '--model-format', 'OpenAI', '--sku-name', 'GlobalStandard', '--sku-capacity', "$($dep.capacity)", '-o', 'none')
        }
    }

    $peCheck = & az network private-endpoint show --name $ft.pe --resource-group $ResourceGroup --query name -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $peCheck) {
        Invoke-Checked az @('network', 'private-endpoint', 'create', '--name', $ft.pe, '--resource-group', $ResourceGroup, '--location', $Location, '--subnet', $foundryPeSubnetId, '--private-connection-resource-id', $fId, '--group-id', 'account', '--connection-name', $ft.conn, '-o', 'none')
        Invoke-Checked az @('network', 'private-endpoint', 'dns-zone-group', 'create', '--name', $ft.dzg, '--endpoint-name', $ft.pe, '--resource-group', $ResourceGroup, '--private-dns-zone', 'privatelink.openai.azure.com', '--zone-name', 'openai', '-o', 'none')
    }
    Invoke-Checked az @('resource', 'update', '--ids', $fId, '--set', 'properties.publicNetworkAccess=Disabled', '-o', 'none')
}

# 3. Cosmos DB (Serverless + Vector Search) + Private Endpoint + Disable Public Access
$cosmosCheck = & az cosmosdb show --name $CosmosName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $cosmosCheck) {
    Invoke-Checked az @('cosmosdb', 'create', '--name', $CosmosName, '--resource-group', $ResourceGroup, '--locations', "regionName=$CosmosLocation", '--capabilities', 'EnableServerless', 'EnableNoSQLVectorSearch', '-o', 'none')
}
$cosmosId = Invoke-AzValue @('cosmosdb', 'show', '--name', $CosmosName, '--resource-group', $ResourceGroup, '--query', 'id', '-o', 'tsv')
$cosmosEndpoint = Invoke-AzValue @('cosmosdb', 'show', '--name', $CosmosName, '--resource-group', $ResourceGroup, '--query', 'documentEndpoint', '-o', 'tsv')

$dbCheck = & az cosmosdb sql database show --account-name $CosmosName --resource-group $ResourceGroup --name 'ragdb' --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $dbCheck) {
    Invoke-Checked az @('cosmosdb', 'sql', 'database', 'create', '--account-name', $CosmosName, '--resource-group', $ResourceGroup, '--name', 'ragdb', '-o', 'none')
}

$contCheck = & az cosmosdb sql container show --account-name $CosmosName --resource-group $ResourceGroup --database-name 'ragdb' --name 'chunks' --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $contCheck) {
    $vecPolicyPath = Join-Path $env:TEMP 'cosmos-vec-policy.json'
    $idxPolicyPath = Join-Path $env:TEMP 'cosmos-idx-policy.json'
    @'
{"vectorEmbeddings":[{"path":"/embedding","dataType":"float32","distanceFunction":"cosine","dimensions":1536}]}
'@ | Set-Content -LiteralPath $vecPolicyPath -Encoding utf8
    @'
{"indexingMode":"consistent","includedPaths":[{"path":"/*"}],"excludedPaths":[{"path":"/embedding/*"}],"vectorIndexes":[{"path":"/embedding","type":"diskANN"}]}
'@ | Set-Content -LiteralPath $idxPolicyPath -Encoding utf8
    Invoke-Checked az @('cosmosdb', 'sql', 'container', 'create', '--account-name', $CosmosName, '--resource-group', $ResourceGroup, '--database-name', 'ragdb', '--name', 'chunks', '--partition-key-path', '/source', '--vector-embeddings', "@$vecPolicyPath", '--idx', "@$idxPolicyPath", '-o', 'none')
    Remove-Item -LiteralPath $vecPolicyPath, $idxPolicyPath -Force -ErrorAction SilentlyContinue
}

$peCosmosCheck = & az network private-endpoint show --name 'pe-cosmos-s3' --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $peCosmosCheck) {
    Invoke-Checked az @('network', 'private-endpoint', 'create', '--name', 'pe-cosmos-s3', '--resource-group', $ResourceGroup, '--location', $Location, '--subnet', $cosmosPeSubnetId, '--private-connection-resource-id', $cosmosId, '--group-id', 'Sql', '--connection-name', 'conn-cosmos-s3', '-o', 'none')
    Invoke-Checked az @('network', 'private-endpoint', 'dns-zone-group', 'create', '--name', 'dzg-cosmos', '--endpoint-name', 'pe-cosmos-s3', '--resource-group', $ResourceGroup, '--private-dns-zone', 'privatelink.documents.azure.com', '--zone-name', 'cosmos', '-o', 'none')
}
Invoke-Checked az @('cosmosdb', 'update', '--name', $CosmosName, '--resource-group', $ResourceGroup, '--public-network-access', 'DISABLED', '-o', 'none')

# 4. ACR + Build Image
$acrCheck = & az acr show --name $AcrName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $acrCheck) {
    Invoke-Checked az @('acr', 'create', '--name', $AcrName, '--resource-group', $ResourceGroup, '--sku', 'Basic', '--location', $Location, '-o', 'none')
}
Invoke-Checked az @('acr', 'build', '--no-logs', '--registry', $AcrName, '--image', 'ai-scenario-3-app:1', (Join-Path $PSScriptRoot 'app'))

# 5. AKS in VNet with Azure CNI + NetworkPolicy + Workload Identity
$aksCheck = & az aks show --name $AksName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $aksCheck) {
    Invoke-Checked az @('aks', 'create', '--resource-group', $ResourceGroup, '--name', $AksName, '--location', $Location, '--node-count', '2', '--node-vm-size', 'Standard_D2s_v3', '--vnet-subnet-id', $aksSubnetId, '--network-plugin', 'azure', '--network-policy', 'azure', '--enable-oidc-issuer', '--enable-workload-identity', '--attach-acr', $AcrName, '--generate-ssh-keys', '-o', 'none')
}
$oidcIssuer = Invoke-AzValue @('aks', 'show', '--name', $AksName, '--resource-group', $ResourceGroup, '--query', 'oidcIssuerProfile.issuerUrl', '-o', 'tsv')
Invoke-Checked az @('aks', 'get-credentials', '--resource-group', $ResourceGroup, '--name', $AksName, '--overwrite-existing')

# 6. Keyless Workload Identities + RBAC
foreach ($idSpec in @(
    @{ name = 'id-litellm-s3'; sa = 'litellm'; fc = 'fc-litellm-s3' },
    @{ name = 'id-rag-app-s3'; sa = 'rag-app'; fc = 'fc-rag-app-s3' }
)) {
    $c = & az identity show --name $idSpec.name --resource-group $ResourceGroup --query clientId -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $c) {
        Invoke-Checked az @('identity', 'create', '--name', $idSpec.name, '--resource-group', $ResourceGroup, '--location', $Location, '-o', 'none')
    }
    $fc = & az identity federated-credential show --name $idSpec.fc --identity-name $idSpec.name --resource-group $ResourceGroup --query name -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $fc) {
        Invoke-Checked az @('identity', 'federated-credential', 'create', '--name', $idSpec.fc, '--identity-name', $idSpec.name, '--resource-group', $ResourceGroup, '--issuer', $oidcIssuer, '--subject', "system:serviceaccount:${namespace}:$($idSpec.sa)", '--audience', 'api://AzureADTokenExchange', '-o', 'none')
    }
}

$litellmClientId = Invoke-AzValue @('identity', 'show', '--name', 'id-litellm-s3', '--resource-group', $ResourceGroup, '--query', 'clientId', '-o', 'tsv')
$litellmPrincipalId = Invoke-AzValue @('identity', 'show', '--name', 'id-litellm-s3', '--resource-group', $ResourceGroup, '--query', 'principalId', '-o', 'tsv')
$appClientId = Invoke-AzValue @('identity', 'show', '--name', 'id-rag-app-s3', '--resource-group', $ResourceGroup, '--query', 'clientId', '-o', 'tsv')
$appPrincipalId = Invoke-AzValue @('identity', 'show', '--name', 'id-rag-app-s3', '--resource-group', $ResourceGroup, '--query', 'principalId', '-o', 'tsv')

foreach ($fId in $foundryIds) {
    $foundryRoleCount = & az role assignment list --assignee $litellmPrincipalId --scope $fId --query "[?roleDefinitionName=='Cognitive Services OpenAI User'] | length(@)" -o tsv
    if ($LASTEXITCODE -ne 0 -or $foundryRoleCount -eq '0') {
        Invoke-Checked az @('role', 'assignment', 'create', '--assignee-object-id', $litellmPrincipalId, '--assignee-principal-type', 'ServicePrincipal', '--role', 'Cognitive Services OpenAI User', '--scope', $fId, '-o', 'none')
    }
}

$cosmosRoleCount = & az cosmosdb sql role assignment list --account-name $CosmosName --resource-group $ResourceGroup --query "[?principalId=='$appPrincipalId'] | length(@)" -o tsv
if ($LASTEXITCODE -ne 0 -or $cosmosRoleCount -eq '0') {
    Invoke-Checked az @('cosmosdb', 'sql', 'role', 'assignment', 'create', '--account-name', $CosmosName, '--resource-group', $ResourceGroup, '--role-definition-name', 'Cosmos DB Built-in Data Contributor', '--principal-id', $appPrincipalId, '--scope', '/', '-o', 'none')
}

# 7. Deploy Postgres + LiteLLM
$k8sDir = Join-Path $PSScriptRoot 'k8s'
Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir '00-namespace.yaml'))

$pgPass = New-RandomSecret
$masterKey = New-RandomSecret -Prefix 'sk-'
$dbUrl = "postgresql://litellm:${pgPass}@postgres:5432/litellm"
$dbSecretYaml = & kubectl --context $AksName -n $namespace create secret generic litellm-db-secret `
    --from-literal="postgres-password=$pgPass" `
    --from-literal="litellm-master-key=$masterKey" `
    --from-literal="database-url=$dbUrl" `
    --dry-run=client -o yaml
$dbSecretYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply litellm-db-secret' }

Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'postgres.yaml'))
Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'redis.yaml'))
Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', 'deployment/postgres', '--timeout=5m')
Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', 'deployment/redis', '--timeout=5m')

$litellmCfg = (Get-Content -LiteralPath (Join-Path $k8sDir 'litellm-config.yaml') -Raw) `
    -replace 'FOUNDRY_PRIMARY_HOST_PLACEHOLDER', $FoundryName `
    -replace 'FOUNDRY_SECONDARY_HOST_PLACEHOLDER', $SecondaryFoundryName `
    -replace 'azure/gpt-5\.4-nano', "azure/$FastModel" `
    -replace 'azure/gpt-4o', "azure/$CapableModel" `
    -replace 'azure/text-embedding-3-small', "azure/$EmbedModel"
$litellmCfg | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply litellm-config.yaml' }

$litellmYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'litellm.yaml') -Raw) `
    -replace 'LITELLM_MI_CLIENT_ID_PLACEHOLDER', $litellmClientId
$litellmYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply litellm.yaml' }
Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', 'deployment/litellm', '--timeout=10m')

# 8. Generate two isolated virtual keys (App A strict, App B standard) via LiteLLM
$pf = Start-Process -FilePath kubectl -ArgumentList '--context', $AksName, '-n', $namespace, 'port-forward', '--address', '127.0.0.1', 'service/litellm', '4099:4000' -PassThru -WindowStyle Hidden
try {
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        try {
            $null = Invoke-RestMethod -Uri 'http://127.0.0.1:4099/health/liveliness' -TimeoutSec 2
            $ready = $true; break
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw 'LiteLLM port-forward did not become ready' }

    $authHdr = @{ Authorization = "Bearer $masterKey" }
    $keyARes = Invoke-RestMethod -Uri 'http://127.0.0.1:4099/key/generate' -Method Post -Headers $authHdr -ContentType 'application/json' -Body '{"key_alias":"rag-app-a","rpm_limit":2,"max_budget":1.0,"models":["auto","embed"]}'
    $keyBRes = Invoke-RestMethod -Uri 'http://127.0.0.1:4099/key/generate' -Method Post -Headers $authHdr -ContentType 'application/json' -Body '{"key_alias":"rag-app-b","rpm_limit":30,"max_budget":10.0,"models":["auto","embed"]}'

    (& kubectl --context $AksName -n $namespace create secret generic app-a-gateway-secret --from-literal="gateway-api-key=$($keyARes.key)" --dry-run=client -o yaml) | & kubectl --context $AksName apply -f -
    (& kubectl --context $AksName -n $namespace create secret generic app-b-gateway-secret --from-literal="gateway-api-key=$($keyBRes.key)" --dry-run=client -o yaml) | & kubectl --context $AksName apply -f -
} finally {
    if ($pf -and -not $pf.HasExited) { Stop-Process -Id $pf.Id -Force }
}

# 9. Deploy Apps + NetworkPolicies
$appYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'app.yaml') -Raw) `
    -replace 'APP_MI_CLIENT_ID_PLACEHOLDER', $appClientId `
    -replace 'ACR_PLACEHOLDER', "$AcrName.azurecr.io" `
    -replace 'COSMOS_ENDPOINT_PLACEHOLDER', $cosmosEndpoint
$appYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply app.yaml' }

Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'network-policies.yaml'))

foreach ($dep in @('rag-app-a', 'rag-app-b')) {
    Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', "deployment/$dep", '--timeout=10m')
}

Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'get', 'pods,svc,networkpolicy')
Write-Host "Ready. PrimaryFoundry=$FoundryName ($Location), SecondaryFoundry=$SecondaryFoundryName ($SecondaryLocation), Cosmos=$CosmosName, AKS=$AksName ($Location). Run .\test.ps1 next."
