# Self-hosted LLM inference on Windows and AKS

A single llama.cpp server runs [Qwen2.5 0.5B Instruct Q4_K_M](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/main/qwen2.5-0.5b-instruct-q4_k_m.gguf) behind a ClusterIP service. This small open-weight model is intended for integration tests. Expect limited reasoning quality. The server handles one generation at a time with a 4096-token context.

## Relase workflow
Download model
       ↓
SHA-256 verification
       ↓
Trivy vulnerability scanning
       ↓
ModelAudit security scanning
       ↓
Isolated inference testing
       ↓
Cosign signing and verification
       ↓
Kubernetes deployment

## Use the existing Windows cluster

Start Docker Desktop in Linux container mode. Run PowerShell from this repository. The smoke test opens a temporary loopback tunnel, checks health, sends a prompt and closes the tunnel.

```powershell
.\smoke.ps1 -Prompt 'Explain Kubernetes in two sentences.'
```

For a long-running OpenAI-compatible endpoint, keep this running in a separate terminal.

```powershell
$cfg = "$HOME\.kube\inference-kind.yaml"
kubectl --kubeconfig $cfg --context kind-inference -n inference port-forward --address 127.0.0.1 svc/llm 8080:8080
```

Use base URL http://127.0.0.1:8080/v1 and model `qwen`. In-cluster clients use http://llm.inference.svc.cluster.local:8080/v1. The API has no authentication. Use a trusted cluster and keep the tunnel on loopback. Inspect /health and /metrics on port 8080.

```powershell
$body = @{model='qwen'; messages=@(@{role='user'; content='Write a haiku about snow.'}); max_tokens=80} | ConvertTo-Json -Depth 4
(Invoke-RestMethod http://127.0.0.1:8080/v1/chat/completions -Method Post -ContentType application/json -Body $body).choices[0].message.content
```

## Recreate or update

Use Python 3.11+, Docker Desktop with Buildx, kubectl with Kustomize and [kind](https://kind.sigs.k8s.io/). Allow outbound access to package and image registries and Hugging Face during preparation. Keep the Docker daemon and build cache trusted.

```powershell
$cfg = "$HOME\.kube\inference-kind.yaml"
# Only for a new cluster
kind create cluster --name inference --kubeconfig $cfg --wait 120s

# Once per operator, enter and confirm a nonempty password
python gate/release.py --init-key

# Verify container packages, GGUF and inference without a signing key or cluster changes
python gate/release.py --check-only

# Scan, test and sign locally
python gate/release.py

# Repeat checks and deploy to kind-inference only on success
python gate/release.py --deploy-local
if ($LASTEXITCODE -eq 0) { .\smoke.ps1 }
```

Set `$env:KIND_EXE` to the full executable path if kind is outside PATH. Run the workflow from the repo root. Do not apply the raw Kustomize templates. They deliberately contain an unusable weights reference and checksum placeholder.

### Model release checks

1. Build a candidate image from the public GGUF and verify its pinned SHA-256. Docker may reuse cached layers. Recheck the digest on every run.
2. [Trivy](https://trivy.dev/) scans exported model, CPU server and ModelAudit images for OS and library vulnerabilities. Docker supplies the installed Python dependencies, including transitive packages. Each scan must identify the expected image ID and OS package inventory. The scanner image must also contain a Python inventory. Any High or Critical finding blocks release, including findings without a fix. Reports include lower severities. Update affected images or dependencies and rerun. Scanner errors also stop promotion.
3. [ModelAudit](https://github.com/promptfoo/modelaudit) checks the GGUF offline. The isolated CPU server must pass health and chat tests.
4. [Cosign](https://docs.sigstore.dev/) signs the scanned Docker archive with the encrypted local key and verifies the detached signature using the operator's public key. Only then is approval recorded. With `--deploy-local`, kind loads this exact archive. Kubernetes verifies the GGUF checksum and copies it to a per-pod emptyDir. Existing PVCs remain untouched.

### Troubleshooting blocked releases

The Trivy version notice is disabled independently of vulnerability DB updates. A blocked release lists affected images and package finding counts. Use the printed evidence directory to inspect each package and available fix.

```powershell
$run = Get-ChildItem .model-gate -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Get-ChildItem $run.FullName -Filter 'trivy-*.json' | ForEach-Object {
    $image = $_.BaseName
    (Get-Content $_.FullName -Raw | ConvertFrom-Json).Results.Vulnerabilities |
        Where-Object Severity -In HIGH,CRITICAL |
        Select-Object @{n='Image';e={$image}},PkgName,VulnerabilityID,InstalledVersion,FixedVersion
}
```

The CPU build copies the pinned upstream llama.cpp binaries into a patched Ubuntu runtime. ModelAudit runs in a Python virtual environment on Ubuntu 24.04. BuildKit can reuse cached OS updates. To refresh packages after a security update, rebuild the affected stage with `docker buildx build --no-cache --load -t inference-quarantine:runtime -f gate/Runtime.Dockerfile gate` or the corresponding Scanner.Dockerfile. Rerun the release checks. The local deployment loads both the tested runtime and the signed weights archive into kind.

### Keys and reports

Docker pulls Trivy and Cosign by digest. Trivy refreshes its vulnerability DB in the `inference-trivy` Docker volume. Allow outbound registry access. Signing and verification run without network access or public transparency log publication. Cosign warns about this local-only trust model. Store and protect `~/.inference-cosign/cosign.key` and independently protect the trusted `cosign.pub`. Sign only on a trusted host and Docker daemon. Interactive prompts hide the password. For automation inject `COSIGN_PASSWORD` through a secret manager. Never commit the key or password.

Inspect the printed run directory under `.model-gate/`. It contains `trivy-model.json`, `trivy-runtime.json`, `trivy-scanner.json` and, when reached, ModelAudit's `scan.json`. Successful releases retain a roughly 500 MB `model.tar`, `model.sig` and `approved.json`. The signature covers the archive only. A Docker tag alone is never evidence of approval.

```powershell
python gate/release.py --verify .model-gate/<run-directory>
python -m unittest discover -s gate
# Optional Docker integration test with temporary keys
python -m gate.test_cosign
```

This pipeline checks local releases. It cannot rule out model backdoors or enforce admission for manual Kubernetes changes. The detached signature does not transfer to a registry push. For AKS, scan the CUDA runtime separately and sign and verify the pushed OCI manifest by registry digest before rollout.

```powershell
kubectl --kubeconfig $cfg -n inference describe pods
kubectl --kubeconfig $cfg -n inference logs deploy/llm -c install-approved
kubectl --kubeconfig $cfg -n inference logs deploy/llm -c server --tail=50
# Stop compute but retain the cache. Rerun the release workflow to resume.
kubectl --kubeconfig $cfg -n inference scale deploy/llm --replicas=0
# Permanent teardown including cluster storage, only for this dedicated cluster
# kind delete cluster --name inference --kubeconfig $cfg
```

## Move to AKS

1. Prepare an isolated AKS environment with a default dynamic storage class and a [Linux NVIDIA GPU node pool](https://learn.microsoft.com/en-us/azure/aks/use-nvidia-gpu). Verify drivers and the device plugin advertise GPUs. The overlay tolerates `sku=gpu:NoSchedule`. Adjust it for your pool's taints.
2. The [CUDA server](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md) requests one GPU through its limit and sets 99 layers for offload. Pin the CUDA image to a tested digest before promotion. The small model is useful for parity checks, but dedicating a GPU to it may be uneconomical.
3. Push only the image recorded in the successful run's `approved.json` to your private registry. Render `kubectl kustomize deploy/aks`, substitute the weights placeholder with the registry image pinned by digest and `MODEL_SHA256` with that run's sha256. Review and test the GPU runtime in staging before production. The local test covers CPU only.

```powershell
$aks = 'replace-with-aks-context'
kubectl --context $aks get nodes -o 'custom-columns=NODE:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
kubectl --context $aks apply -f reviewed-aks.yaml
.\smoke.ps1 -Kubeconfig "$HOME\.kube\config" -Context $aks
kubectl --context $aks -n inference logs deploy/llm -c server | Select-String 'CUDA|offload'
```

Confirm GPU offload in the logs and benchmark real prompts before moving traffic. For shared access add authentication, TLS, rate limits and network policies. Budget ephemeral storage for each replica. Removing the workload may leave GPU nodes running and billable.
