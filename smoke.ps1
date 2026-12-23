param(
    [string]$Kubeconfig = "$HOME\.kube\inference-kind.yaml",
    [string]$Context = 'kind-inference',
    [string]$Prompt = 'What is the capital of France? Answer in one word.'
)
$ErrorActionPreference = 'Stop'
$cluster = @('--kubeconfig', $Kubeconfig, '--context', $Context, '-n', 'inference')
kubectl @cluster rollout status deployment/llm --timeout=15m
if ($LASTEXITCODE) { throw 'Deployment unavailable' }

# Let kubectl choose a free loopback port and read it from its startup message.
$log = New-TemporaryFile
try {
    $exe = (Get-Command kubectl.exe).Source
    # Chocolatey launches a child process that can outlive its shim.
    $native = Join-Path (Split-Path $exe) "..\lib\kubernetes-cli\tools\kubernetes\client\bin\kubectl.exe"
    if (Test-Path $native) { $exe = (Resolve-Path $native).Path }
    $forward = Start-Process $exe -ArgumentList "--kubeconfig `"$Kubeconfig`" --context `"$Context`" -n inference port-forward --address 127.0.0.1 service/llm :8080" -WindowStyle Hidden -RedirectStandardOutput $log.FullName -PassThru
    for ($i = 0; $i -lt 100; $i++) {
        if ($forward.HasExited) { throw 'Port forwarding failed' }
        if ((Get-Content $log.FullName -Raw) -match '127\.0\.0\.1:(\d+)') {
            $url = "http://127.0.0.1:$($Matches[1])"
            break
        }
        Start-Sleep -Milliseconds 100
    }
    if (!$url) { throw 'Port forwarding timed out' }
    $health = Invoke-RestMethod "$url/health" -TimeoutSec 10
    if ($health.status -ne 'ok') { throw 'Health check failed' }
    $body = @{
        model = 'qwen'
        messages = @(@{role = 'user'; content = $Prompt})
        temperature = 0
        max_tokens = 128
    } | ConvertTo-Json -Depth 4
    $result = Invoke-RestMethod "$url/v1/chat/completions" -Method Post -ContentType 'application/json; charset=utf-8' -Body $body -TimeoutSec 120
    $answer = $result.choices[0].message.content
    if ([string]::IsNullOrWhiteSpace($answer)) { throw 'Empty completion' }
    $answer
} finally {
    if ($forward -and !$forward.HasExited) { $forward.Kill(); $forward.WaitForExit() }
    Remove-Item -LiteralPath $log.FullName
}

