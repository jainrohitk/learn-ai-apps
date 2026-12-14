<#
.SYNOPSIS
End-to-end 1-click deployment for Scenario 2 (Foundry + Key Vault + ACR + AKS + LiteLLM + App).
All parameters have defaults: if globally unique names (AcrName, FoundryName, KeyVaultName)
are omitted, deterministic per-subscription defaults are generated automatically.
#>
param(
    [string]$ResourceGroup = 'rg-ai-scenario-2',
    [string]$Location = 'eastus',
    [string]$AksName = 'aks-ai-scenario-2',
    [string]$IdentityName = 'id-litellm-ai-scenario-2',
    # Leave blank to auto-generate globally unique names per subscription (e.g., acrais2<sub6>).
    [string]$AcrName = '',
    [string]$FoundryName = '',
    [string]$FoundryResourceGroup = '',
    [string]$KeyVaultName = '',
    [string]$KeyVaultResourceGroup = '',
    [string]$FastModel = 'gpt-5.4-nano',
    [string]$FastModelVersion = '2026-03-17',
    [int]$FastCapacity = 50,
    [string]$CapableModel = 'gpt-4o',
    [string]$CapableModelVersion = '2024-11-20',
    [int]$CapableCapacity = 50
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

$subscriptionId = Invoke-AzValue @('account', 'show', '--query', 'id', '-o', 'tsv')
$tenantId = Invoke-AzValue @('account', 'show', '--query', 'tenantId', '-o', 'tsv')
Invoke-Checked kubectl @('version', '--client')

$suffix = ($subscriptionId -replace '-', '').Substring(0, 6).ToLowerInvariant()
if (-not $AcrName) { $AcrName = "acrais2$suffix" }
if (-not $FoundryName) { $FoundryName = "foundry-ais2-$suffix" }
if (-not $FoundryResourceGroup) { $FoundryResourceGroup = $ResourceGroup }
if (-not $KeyVaultName) { $KeyVaultName = "kv-ais2-$suffix" }
if (-not $KeyVaultResourceGroup) { $KeyVaultResourceGroup = $ResourceGroup }

$appImage = "$AcrName.azurecr.io/ai-scenario-2-app:1"

foreach ($rg in @($ResourceGroup, $FoundryResourceGroup, $KeyVaultResourceGroup) | Select-Object -Unique) {
    $rgExists = Invoke-AzValue @('group', 'exists', '--name', $rg)
    if ($rgExists -ne 'true') {
        Invoke-Checked az @('group', 'create', '--name', $rg, '--location', $Location, '-o', 'none')
    }
}

# 1. Microsoft AI Foundry (AIServices) + model deployments
$foundryCheck = & az cognitiveservices account show --name $FoundryName --resource-group $FoundryResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $foundryCheck) {
    Invoke-Checked az @(
        'cognitiveservices', 'account', 'create',
        '--name', $FoundryName,
        '--resource-group', $FoundryResourceGroup,
        '--location', $Location,
        '--kind', 'AIServices',
        '--sku', 'S0',
        '--custom-domain', $FoundryName,
        '--yes',
        '-o', 'none'
    )
}

$foundryEndpoint = Invoke-AzValue @(
    'cognitiveservices', 'account', 'show',
    '--name', $FoundryName,
    '--resource-group', $FoundryResourceGroup,
    '--query', 'properties.endpoints."OpenAI Language Model Instance API"',
    '-o', 'tsv'
)
if (-not $foundryEndpoint) {
    $foundryEndpoint = "https://$FoundryName.openai.azure.com/"
}

foreach ($dep in @(
    @{ name = $FastModel; model = $FastModel; version = $FastModelVersion; capacity = $FastCapacity },
    @{ name = $CapableModel; model = $CapableModel; version = $CapableModelVersion; capacity = $CapableCapacity }
)) {
    $depCheck = & az cognitiveservices account deployment show --name $FoundryName --resource-group $FoundryResourceGroup --deployment-name $dep.name --query name -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $depCheck) {
        Invoke-Checked az @(
            'cognitiveservices', 'account', 'deployment', 'create',
            '--name', $FoundryName,
            '--resource-group', $FoundryResourceGroup,
            '--deployment-name', $dep.name,
            '--model-name', $dep.model,
            '--model-version', $dep.version,
            '--model-format', 'OpenAI',
            '--sku-name', 'GlobalStandard',
            '--sku-capacity', "$($dep.capacity)",
            '-o', 'none'
        )
    }
}

# 2. Azure Key Vault + caller secret-write RBAC
$kvCheck = & az keyvault show --name $KeyVaultName --resource-group $KeyVaultResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $kvCheck) {
    Invoke-Checked az @('keyvault', 'create', '--name', $KeyVaultName, '--resource-group', $KeyVaultResourceGroup, '--location', $Location, '--enable-rbac-authorization', 'true', '-o', 'none')
}
$kvId = Invoke-AzValue @('keyvault', 'show', '--name', $KeyVaultName, '--resource-group', $KeyVaultResourceGroup, '--query', 'id', '-o', 'tsv')

$callerObjectId = & az ad signed-in-user show --query id -o tsv 2>$null
if ($LASTEXITCODE -eq 0 -and $callerObjectId) {
    $callerRole = & az role assignment list --assignee $callerObjectId --scope $kvId --query "[?roleDefinitionName=='Key Vault Secrets Officer'] | length(@)" -o tsv
    if ($LASTEXITCODE -ne 0 -or $callerRole -eq '0') {
        Invoke-Checked az @('role', 'assignment', 'create', '--assignee-object-id', $callerObjectId, '--assignee-principal-type', 'User', '--role', 'Key Vault Secrets Officer', '--scope', $kvId, '-o', 'none')
    }
}

# 3. ACR + build app image
$acrCheck = & az acr show --name $AcrName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $acrCheck) {
    Invoke-Checked az @('acr', 'create', '--name', $AcrName, '--resource-group', $ResourceGroup, '--sku', 'Basic', '--location', $Location, '-o', 'none')
}
Invoke-Checked az @('acr', 'build', '--registry', $AcrName, '--image', 'ai-scenario-2-app:1', (Join-Path $PSScriptRoot 'app'))

# 4. AKS + Workload Identity + Key Vault CSI + Azure Network Policy
$aksCheck = & az aks show --name $AksName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $aksCheck) {
    Invoke-Checked az @(
        'aks', 'create',
        '--resource-group', $ResourceGroup,
        '--name', $AksName,
        '--location', $Location,
        '--node-count', '2',
        '--node-vm-size', 'Standard_D2s_v3',
        '--enable-oidc-issuer',
        '--enable-workload-identity',
        '--enable-addons', 'azure-keyvault-secrets-provider',
        '--network-plugin', 'azure',
        '--network-policy', 'azure',
        '--attach-acr', $AcrName,
        '--generate-ssh-keys',
        '-o', 'none'
    )
}

# 5. Managed Identity + Key Vault read RBAC + OIDC Federation
$miCheck = & az identity show --name $IdentityName --resource-group $ResourceGroup --query clientId -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $miCheck) {
    Invoke-Checked az @('identity', 'create', '--name', $IdentityName, '--resource-group', $ResourceGroup, '--location', $Location, '-o', 'none')
}
$miClientId = Invoke-AzValue @('identity', 'show', '--name', $IdentityName, '--resource-group', $ResourceGroup, '--query', 'clientId', '-o', 'tsv')
$miPrincipalId = Invoke-AzValue @('identity', 'show', '--name', $IdentityName, '--resource-group', $ResourceGroup, '--query', 'principalId', '-o', 'tsv')
$oidcIssuer = Invoke-AzValue @('aks', 'show', '--name', $AksName, '--resource-group', $ResourceGroup, '--query', 'oidcIssuerProfile.issuerUrl', '-o', 'tsv')

$existingRole = & az role assignment list --assignee $miPrincipalId --scope $kvId --query "[?roleDefinitionName=='Key Vault Secrets User'] | length(@)" -o tsv
if ($LASTEXITCODE -ne 0 -or $existingRole -eq '0') {
    Invoke-Checked az @('role', 'assignment', 'create', '--assignee-object-id', $miPrincipalId, '--assignee-principal-type', 'ServicePrincipal', '--role', 'Key Vault Secrets User', '--scope', $kvId, '-o', 'none')
}

$fcCheck = & az identity federated-credential show --name 'fc-litellm-ai-lab' --identity-name $IdentityName --resource-group $ResourceGroup --query name -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $fcCheck) {
    Invoke-Checked az @(
        'identity', 'federated-credential', 'create',
        '--name', 'fc-litellm-ai-lab',
        '--identity-name', $IdentityName,
        '--resource-group', $ResourceGroup,
        '--issuer', $oidcIssuer,
        '--subject', "system:serviceaccount:${namespace}:litellm",
        '--audience', 'api://AzureADTokenExchange',
        '-o', 'none'
    )
}

Invoke-Checked az @('aks', 'get-credentials', '--resource-group', $ResourceGroup, '--name', $AksName, '--overwrite-existing')

# 6. Populate Key Vault secrets + app-only gateway secret
$foundryKey = Invoke-AzValue @('cognitiveservices', 'account', 'keys', 'list', '--name', $FoundryName, '--resource-group', $FoundryResourceGroup, '--query', 'key1', '-o', 'tsv')
Invoke-Checked az @('keyvault', 'secret', 'set', '--vault-name', $KeyVaultName, '--name', 'foundry-api-key', '--value', $foundryKey, '-o', 'none')

$masterKey = & az keyvault secret show --vault-name $KeyVaultName --name 'litellm-master-key' --query value -o tsv 2>$null
if ($LASTEXITCODE -ne 0 -or -not $masterKey) {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $masterKey = 'sk-' + ([Convert]::ToBase64String($bytes) -replace '[+/=]', '')
    Invoke-Checked az @('keyvault', 'secret', 'set', '--vault-name', $KeyVaultName, '--name', 'litellm-master-key', '--value', $masterKey, '-o', 'none')
}

# 7. Apply Kubernetes manifests
$k8sDir = Join-Path $PSScriptRoot 'k8s'
Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir '00-namespace.yaml'))

$secretYaml = & kubectl --context $AksName -n $namespace create secret generic app-gateway-secret --from-literal="gateway-api-key=$masterKey" --dry-run=client -o yaml
if ($LASTEXITCODE -ne 0) { throw 'Failed to render app-gateway-secret' }
$secretYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply app-gateway-secret' }

$litellmConfigYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'litellm-config.yaml') -Raw) `
    -replace 'https://[^/\s"]+\.openai\.azure\.com/', $foundryEndpoint `
    -replace 'model:\s*azure/gpt-5\.4-nano', "model: azure/$FastModel" `
    -replace 'model:\s*azure/gpt-4o', "model: azure/$CapableModel"
$litellmConfigYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply litellm-config.yaml' }

Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'network-policies.yaml'))

$identityYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'litellm-identity.yaml') -Raw) `
    -replace 'azure\.workload\.identity/client-id:\s*"[^"]+"', "azure.workload.identity/client-id: `"$miClientId`""
$identityYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply litellm-identity.yaml' }

$spcYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'secret-provider-class.yaml') -Raw) `
    -replace 'clientID:\s*"[^"]+"', "clientID: `"$miClientId`"" `
    -replace 'keyvaultName:\s*"[^"]+"', "keyvaultName: `"$KeyVaultName`"" `
    -replace 'tenantId:\s*"[^"]+"', "tenantId: `"$tenantId`""
$spcYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply secret-provider-class.yaml' }

$appYaml = (Get-Content -LiteralPath (Join-Path $k8sDir 'app.yaml') -Raw) `
    -replace 'image:\s*\S+/ai-scenario-2-app:1', "image: $appImage"
$appYaml | & kubectl --context $AksName apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Failed to apply app.yaml' }

Invoke-Checked kubectl @('--context', $AksName, 'apply', '-f', (Join-Path $k8sDir 'litellm.yaml'))

Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'restart', 'deployment/ai-assistant', 'deployment/litellm')
foreach ($deployment in @('ai-assistant', 'litellm')) {
    Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'rollout', 'status', "deployment/$deployment", '--timeout=10m')
}

Invoke-Checked kubectl @('--context', $AksName, '-n', $namespace, 'get', 'pods,svc,networkpolicy')
Write-Host "Ready. Foundry=$FoundryName ($foundryEndpoint), KeyVault=$KeyVaultName, AKS=$AksName. Run .\test.ps1 next."
