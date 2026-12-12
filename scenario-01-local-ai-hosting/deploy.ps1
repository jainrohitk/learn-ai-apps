$ErrorActionPreference = 'Stop'
$context = 'kind-ai-scenario-1'
$cluster = 'ai-scenario-1'

function Invoke-Checked {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable failed with exit code $LASTEXITCODE"
    }
}

Invoke-Checked docker @('info', '--format', 'Docker: {{.OSType}}/{{.Architecture}} Memory={{.MemTotal}}')
$clusters = & kind get clusters
if ($LASTEXITCODE -ne 0) { throw 'Could not list kind clusters.' }
if ($clusters -notcontains $cluster) {
    $previousContext = & kubectl config current-context
    Invoke-Checked kind @('create', 'cluster', '--name', $cluster, '--image', 'kindest/node:v1.35.0', '--wait', '120s')
    if ($previousContext) {
        Invoke-Checked kubectl @('config', 'use-context', $previousContext)
    }
}

Invoke-Checked docker @('build', '-t', 'ai-scenario-app:2', (Join-Path $PSScriptRoot 'app'))
Invoke-Checked kind @('load', 'docker-image', 'ai-scenario-app:2', '--name', $cluster)
Invoke-Checked kubectl @('--context', $context, 'apply', '-f', (Join-Path $PSScriptRoot 'k8s'))
# The local image keeps its tag, so explicitly replace running app Pods on redeploy.
Invoke-Checked kubectl @('--context', $context, '-n', 'ai-lab', 'rollout', 'restart', 'deployment/concept-explainer', 'deployment/text-summarizer')
foreach ($deployment in @('portkey', 'vllm-explain', 'vllm-summarize', 'concept-explainer', 'text-summarizer')) {
    Invoke-Checked kubectl @('--context', $context, '-n', 'ai-lab', 'rollout', 'status', "deployment/$deployment", '--timeout=30m')
}
Invoke-Checked kubectl @('--context', $context, '-n', 'ai-lab', 'get', 'pods,svc,pvc')
Write-Host 'Ready. Run .\test.ps1 next. All services are internal to the cluster.'
