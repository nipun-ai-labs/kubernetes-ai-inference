"""Prepare and release the pinned GGUF to a local kind cluster."""
import argparse
import json
import os
import subprocess
import tempfile
if __package__:
    from . import security
else:
    import security
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHA = "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"
PLACEHOLDER = "invalid.invalid/inference/weights:unreleased"
CPU_IMAGE = "invalid.invalid/inference/runtime:unreleased"
REPORTS = ROOT / ".model-gate"
LIMITS = ["--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
          "--user=10001:10001", "--memory=2g", "--cpus=2", "--pids-limit=128",
          "--tmpfs=/work:rw,noexec,nosuid,size=128m", "-e", "HOME=/work", "-e", "TMPDIR=/work"]


def run(*args, timeout=1200):
    return subprocess.run(args, cwd=ROOT, check=True, stdout=subprocess.PIPE,
                          text=True, encoding="utf-8", timeout=timeout).stdout.strip()


def build(name, *args):
    print("Building", name, flush=True)
    tag = "inference-quarantine:" + name.lower()
    run("docker", "buildx", "build", "--load", "-t", tag, "-f", f"gate/{name}.Dockerfile", *args, "gate")
    return run("docker", "image", "inspect", "--format", "{{.Id}}", tag)


def probe(server, scanner):
    script = """
import json, time, urllib.request
for _ in range(60):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2) as r:
            if json.load(r)['status'] == 'ok':
                break
    except OSError:
        pass
    time.sleep(1)
else:
    raise RuntimeError('Model never ready')
data = dict(model='qwen', messages=[dict(role='user', content='What is the capital of France? Answer in one word.')], temperature=0, max_tokens=16)
req = urllib.request.Request('http://127.0.0.1:8080/v1/chat/completions', json.dumps(data).encode(), {'Content-Type': 'application/json'})
with urllib.request.urlopen(req, timeout=30) as r:
    print(json.load(r)['choices'][0]['message']['content'])
"""
    # Share the isolated server's loopback interface without publishing a host port.
    answer = run("docker", "run", "--rm", *LIMITS, "--network=container:" + server,
                 scanner, "python", "-c", script, timeout=180)
    if "paris" not in answer.lower():
        raise ValueError("Unexpected inference result")
    return answer

def check_model(scanner, candidate, runtime, directory):
    """
    Scan the GGUF weights for malware and validate inference correctness.
    """
    source = run("docker", "create", "-v", "/tmp", candidate)
    try:
        # Both ModelAudit and llama.cpp read the same weights. Neither can modify the volume.
        mount = ["--volumes-from", source + ":ro"]
        offline = ["--network=none", *LIMITS, *mount]
        digest = run("docker", "run", "--rm", *offline, "--entrypoint", "sha256sum",
                     candidate, "/tmp/model.gguf").split()[0]
        if digest != SHA:
            raise ValueError("Unexpected weights digest")
        print("Scanning GGUF offline", flush=True)
        report = directory / "scan.json"
        with report.open("wb") as out:
            subprocess.run(["docker", "run", "--rm", *offline, scanner,
                            "modelaudit", "scan", "/tmp/model.gguf", "--format", "json",
                            "--strict", "--no-triage"], stdout=out, check=True, timeout=600)
        validate(json.loads(report.read_bytes()))
        print("Testing isolated inference", flush=True)
        server = run("docker", "run", "-d", *offline, runtime, "--model", "/tmp/model.gguf",
                     "--host", "127.0.0.1", "--port", "8080", "--alias", "qwen",
                     "--ctx-size", "4096", "--parallel", "1", "--threads", "2")
        try:
            return probe(server, scanner)
        finally:
            run("docker", "rm", "-f", server)
    finally:
        run("docker", "rm", "-v", source)


def validate(result):
    """
    Inspect the ModelAudit JSON report for any failed checks or missing expected checks.
    """
    required = {
        "success": True, "has_errors": False, "incomplete_coverage": False,
        "files_scanned": 1, "issues": [], "scanner_names": ["gguf"],
        "failed_checks": 0, "bytes_scanned": 491400032,
    }
    metadata = result.get("file_metadata", {}).get("/tmp/model.gguf", {})
    checks = result.get("checks", [])
    if (any(result.get(k) != v for k, v in required.items())
            or metadata.get("file_hashes", {}).get("sha256") != SHA
            or len(checks) != result.get("total_checks")
            or len(checks) != result.get("passed_checks")
            or any(c.get("status") != "passed" for c in checks)
            or not {"File Type Validation", "File Integrity Hash", "Jinja2 SSTI Analysis"}
            <= {c.get("name") for c in checks}):
        raise ValueError("Missing or non-clean scan. Inspect scan.json")


def main():
    """
    Prepare and release the pinned GGUF to a local kind cluster.
    The model is scanned for vulnerabilities and validated for inference correctness before signing and deployment.
    """
    parser = argparse.ArgumentParser()
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--deploy-local", action="store_true")
    actions.add_argument("--check-only", action="store_true", help="Run all scans and inference without signing or deploying")
    actions.add_argument("--init-key", action="store_true")
    actions.add_argument("--verify", type=Path, metavar="RELEASE_DIR")
    args = parser.parse_args()
    if args.init_key:
        return security.init_keys(security.KEYS)
    if args.verify:
        return security.verify(args.verify.resolve(), security.KEYS)
    REPORTS.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=REPORTS))
    print("Evidence:", directory, flush=True)
    base = run("kubectl", "kustomize", "deploy/base")
    if base.count(CPU_IMAGE) != 1:
        raise ValueError("Missing or duplicate CPU runtime placeholder")
    scanner = build("Scanner")
    candidate = build("Model", "--build-arg", "SHA=" + SHA)
    runtime_id = build("Runtime")
    runtime = "docker.io/local/inference-runtime:" + runtime_id.split(":")[1]
    base = base.replace(CPU_IMAGE, runtime)
    images = dict(model=candidate, runtime=runtime_id, scanner=scanner)
    image = "docker.io/local/inference-weights:" + candidate.split(":")[1]
    archive = directory / "model.tar"
    try:
        # A local tag gives the Docker archive its import name. Only a verified
        # signature permits this archive to leave the release directory for kind.
        run("docker", "tag", candidate, image)
        digest = security.scan_images(images, directory, image)
        answer = check_model(scanner, candidate, runtime_id, directory)
        # Model checks can take minutes. Detect archive replacement before signing.
        if security.archive_digest(directory) != digest:
            raise ValueError("Model archive changed after Trivy scan")
        if args.check_only:
            archive.unlink()
            print("Checks passed. No signing or deployment requested.")
            return
        security.sign(directory, security.KEYS)
        security.verify(directory, security.KEYS)
    except BaseException:
        archive.unlink(missing_ok=True)
        raise
    run("docker", "tag", runtime_id, runtime)
    (directory / "approved.json").write_text(json.dumps(dict(
        sha256=SHA, scanner=scanner, runtime=runtime, image=image, answer=answer,
        image_ids=images, trivy=security.TRIVY, cosign=security.COSIGN,
        archive="model.tar", archive_sha256=digest, signature="model.sig"), indent=2))
    print("Approved", image, flush=True)
    if args.deploy_local:
        cfg = Path.home() / ".kube/inference-kind.yaml"
        kind = os.environ.get("KIND_EXE", "kind")
        # Load the same CPU build used for the offline probe. The CUDA overlay has its own image.
        if run("docker", "image", "inspect", "--format", "{{.Id}}", runtime) != runtime_id:
            raise ValueError("Runtime tag changed after scanning")
        run(kind, "load", "docker-image", runtime, "--name", "inference")
        # Import the verified bytes directly. Resolving a mutable Docker tag here could load another image.
        run(kind, "load", "image-archive", archive, "--name", "inference")
        manifest = directory / "local.yaml"
        manifest.write_text(render(base, image), encoding="utf-8")
        print(run("kubectl", "--kubeconfig", cfg, "--context", "kind-inference",
                  "apply", "-f", manifest))


def render(template, image):
    """
    Replace the placeholder image and pinned GGUF digest in the deployment template.
    """
    if template.count(PLACEHOLDER) != 1 or template.count("MODEL_SHA256") != 1:
        raise ValueError("Unexpected deployment template")
    return template.replace(PLACEHOLDER, image).replace("MODEL_SHA256", SHA)


if __name__ == "__main__":
    try:
        main()
    except security.VulnerabilityError as error:
        raise SystemExit(str(error)) from None
