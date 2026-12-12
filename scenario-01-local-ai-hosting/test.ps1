param([switch]$IncludeRecovery)

$ErrorActionPreference = 'Stop'
$context = 'kind-ai-scenario-1'

function Invoke-Lab {
    param([string[]]$Arguments)
    & kubectl --context $context -n ai-lab @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "kubectl failed with exit code $LASTEXITCODE"
    }
}

Invoke-Lab @('exec', 'deployment/concept-explainer', '--', 'python', '/app/smoke.py')

if ($IncludeRecovery) {
    Write-Host 'Temporarily stopping Portkey to prove the apps do not bypass it.'
    try {
        Invoke-Lab @('scale', 'deployment/portkey', '--replicas=0')
        Invoke-Lab @('wait', '--for=delete', 'pod', '-l', 'app=portkey', '--timeout=120s')
        $checkFailure = @'
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen
for app in ("concept-explainer", "text-summarizer"):
    request = Request("http://" + app + ":8080/ask",
        data=b'{"prompt":"Hello"}', headers={"Content-Type":"application/json"})
    try:
        urlopen(request, timeout=130)
    except HTTPError as error:
        assert error.code == 503, (app, error.code)
        print(app, error.code, json.load(error))
        error.close()
    else:
        raise AssertionError(app + " unexpectedly worked without Portkey")
'@
        Invoke-Lab @('exec', 'deployment/concept-explainer', '--', 'python', '-c', $checkFailure)
    }
    finally {
        Invoke-Lab @('scale', 'deployment/portkey', '--replicas=1')
        Invoke-Lab @('rollout', 'status', 'deployment/portkey', '--timeout=120s')
    }

    foreach ($backend in @('vllm-explain', 'vllm-summarize')) {
        Write-Host "Stopping $backend to check route isolation; its cache should survive."
        try {
            Invoke-Lab @('scale', "deployment/$backend", '--replicas=0')
            Invoke-Lab @('wait', '--for=delete', 'pod', '-l', "app=$backend", '--timeout=120s')
            Invoke-Lab @('exec', 'deployment/concept-explainer', '--', 'python', '/app/smoke.py', '--unavailable', $backend)
        }
        finally {
            Invoke-Lab @('scale', "deployment/$backend", '--replicas=1')
            Invoke-Lab @('rollout', 'status', "deployment/$backend", '--timeout=15m')
        }
    }
    Invoke-Lab @('exec', 'deployment/concept-explainer', '--', 'python', '/app/smoke.py')
}
