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

Use Docker Desktop, kubectl with Kustomize and [kind](https://kind.sigs.k8s.io/). The original setup used kind v0.23.0 with Kubernetes v1.30.0. For a fresh install use supported versions with a matching kubectl client. Allow 4 GB or more for Docker and outbound access to image registries and Hugging Face including its download redirects.

```powershell
$cfg = "$HOME\.kube\inference-kind.yaml"
# Only for a new cluster
kind create cluster --name inference --kubeconfig $cfg --wait 120s

# Apply or update
kubectl --kubeconfig $cfg --context kind-inference apply -k deploy/base
.\smoke.ps1
```

The init container checks the SHA-256 on every start. A missing or invalid file triggers a fresh download into a partial file. Only verified weights become visible to the server. The 2 GiB claim uses the default storage class. Recreate updates cause downtime so a single writer can reuse the volume. To change models update the URL, published SHA-256, alias, test and resource sizing together.

```powershell
kubectl --kubeconfig $cfg -n inference describe pods
kubectl --kubeconfig $cfg -n inference logs deploy/llm -c download
kubectl --kubeconfig $cfg -n inference logs deploy/llm -c server --tail=50
# Stop compute but retain the cache. Apply the base again to resume.
kubectl --kubeconfig $cfg -n inference scale deploy/llm --replicas=0
# Permanent teardown including cached weights, only for this dedicated cluster
# kind delete cluster --name inference --kubeconfig $cfg
```

## Move to AKS

1. Prepare an isolated AKS environment with a default dynamic storage class and a [Linux NVIDIA GPU node pool](https://learn.microsoft.com/en-us/azure/aks/use-nvidia-gpu). Verify drivers and the device plugin advertise GPUs. The overlay tolerates `sku=gpu:NoSchedule`. Adjust it for your pool's taints.
2. The [CUDA server](https://github.com/ggml-org/llama.cpp/blob/master/docs/docker.md) requests one GPU through its limit and sets 99 layers for offload. Pin the CUDA image to a tested digest before promotion. The small model is useful for parity checks, but dedicating a GPU to it may be uneconomical.
3. Choose the AKS context explicitly. Review the rendered resources and the GPU cost before applying. The new volume downloads its own copy of the same model.

```powershell
$aks = 'replace-with-aks-context'
kubectl --context $aks get nodes -o 'custom-columns=NODE:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'
kubectl kustomize deploy/aks
kubectl --context $aks apply -k deploy/aks
.\smoke.ps1 -Kubeconfig "$HOME\.kube\config" -Context $aks
kubectl --context $aks -n inference logs deploy/llm -c server | Select-String 'CUDA|offload'
```

Confirm GPU offload in the logs and benchmark real prompts before moving traffic. For shared access add authentication, TLS, rate limits and network policies. Plan separate storage per replica before scaling out. Removing the workload may leave GPU nodes running and billable.
