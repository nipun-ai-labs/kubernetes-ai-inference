# Self-hosted LLM inference on Windows and AKS

A single llama.cpp server runs [Qwen2.5 0.5B Instruct Q4_K_M](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/main/qwen2.5-0.5b-instruct-q4_k_m.gguf) behind a ClusterIP service. This small open-weight model is intended for integration tests. Expect limited reasoning quality. The server handles one generation at a time with a 4096-token context.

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

# Scan and test only
python gate/release.py

# Repeat checks and deploy to kind-inference only on success
python gate/release.py --deploy-local
if ($LASTEXITCODE -eq 0) { .\smoke.ps1 }
```

Set `$env:KIND_EXE` to the full executable path if kind is outside PATH. Run the workflow from the repo root. Do not apply the raw Kustomize templates. They deliberately contain an unusable weights reference and checksum placeholder.

### Model release checks

1. Build a candidate image from the public GGUF and verify its pinned SHA-256. Docker may reuse cached layers. Recheck the digest on every run.
2. Run [ModelAudit](https://github.com/promptfoo/modelaudit) on the read-only GGUF with strict scanning, no AI triage and no network. Inspect the per-run report under `.model-gate/` if a check fails.
3. Start the pinned CPU inference image with no external network, dropped capabilities, an unprivileged user and resource limits. Check health and a deterministic chat prompt over its private loopback interface.
4. Only after success tag the candidate and write `approved.json`. Local deployment imports that image into kind and renders `local.yaml`. The init container verifies the bundled weights and copies them into an emptyDir mounted read-only by the server. No Hugging Face access is needed in Kubernetes. Previous PVCs are left untouched.

A failure before promotion leaves the running deployment unchanged. A passing scan cannot rule out poisoned training data, backdoors or runtime vulnerabilities. This workflow assumes trusted operators. It does not enforce cluster admission or perform OS package CVE scanning. Review the upstream source, digest, scanner version and probe when changing models.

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
