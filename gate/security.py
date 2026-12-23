"""Local Docker archive scanning and detached Cosign signatures."""
import hashlib
import json
import os
import subprocess
from getpass import getpass
from pathlib import Path

# trivy image with a pinned digest to avoid accidental upgrades. The Trivy cache is shared in a Docker volume.
TRIVY = "aquasec/trivy:0.71.0@sha256:016eae51fdcf989332a5404af7e8f625cd5d95d7c0907a221d080a996f556500"
# cosign image with a pinned digest to avoid accidental upgrades. The Cosign cache is shared in a Docker volume.
COSIGN = "ghcr.io/sigstore/cosign/cosign:v3.0.5@sha256:be924970ba7438c22e18067dec5637946d6566eac711f5bedd1584e7137008fb"
# The operator's key pair is stored in the user's home directory outside the release directory. The private key is used to sign the model archive, and the public key is used to verify the signature.
KEYS = Path.home() / ".inference-cosign"


def docker(*args, password=None, output=None):
    """
    Run a Docker command with optional password and output stream. The COSIGN_PASSWORD environment variable is set for Cosign commands. The output stream is used for capturing command output, such as Trivy JSON reports.
    """
    env = os.environ.copy()
    if password:
        env["COSIGN_PASSWORD"] = password
    subprocess.run(["docker", *args], env=env, stdout=output, check=True, timeout=1200)


def findings(report, expected, python_packages=False):
    """
    Inspect a Trivy JSON report for high or critical vulnerabilities. The expected image ID is checked to ensure the report matches the scanned image.
    """
    # Match the scanned image ID even when Docker exported the archive by tag.
    if (report.get("SchemaVersion") != 2 or report.get("ArtifactType") != "container_image"
            or report["Metadata"]["ImageID"] != expected):
        raise ValueError("Missing or mismatched Trivy image identity")
    results = report["Results"]
    # An empty findings list is meaningful only if Trivy inventoried the expected packages.
    if not any(r.get("Class") == "os-pkgs" and r.get("Packages") for r in results):
        raise ValueError("No OS inventory")
    if python_packages and not any(r.get("Type") == "python-pkg" and r.get("Packages") for r in results):
        raise ValueError("No Python dependency inventory")
    return [v["VulnerabilityID"] for r in results for v in r.get("Vulnerabilities", [])
            if v["Severity"] in ("HIGH", "CRITICAL")]


def archive_digest(directory):
    """
    Compute the SHA256 digest of the model archive. This is used to detect any changes after scanning and before signing.
    """
    with (directory / "model.tar").open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class VulnerabilityError(ValueError):
    """Release policy rejected one or more complete Trivy reports."""


def scan_images(images, directory, model_tag):
    """
    Scan the model, runtime, and scanner images for high or critical vulnerabilities.
    The model image is saved to a local archive for later Cosign signing and verification.
    """
    blocked = {}
    for name, image_id in images.items():
        print("Scanning", name, flush=True)
        archive = directory / (name + ".tar")
        report = directory / ("trivy-" + name + ".json")
        try:
            docker("save", "-o", str(archive), model_tag if name == "model" else image_id)
            if name == "model":
                digest = archive_digest(directory)
            # A read-only archive lets Trivy inspect layers without access to the Docker socket.
            with report.open("wb") as stream:
                docker("run", "--rm", "-v", "inference-trivy:/root/.cache/trivy",
                       "-v", f"{archive}:/image.tar:ro", TRIVY, "image", "--input", "/image.tar",
                       "--scanners", "vuln", "--pkg-types", "os,library", "--list-all-pkgs",
                       "--skip-version-check", "--no-progress", "--format", "json", "--timeout", "15m", output=stream)
            issues = findings(json.loads(report.read_bytes()), image_id, name == "scanner")
            # Collect all blocking counts so one run identifies every image needing fixes.
            if issues:
                blocked[name] = len(issues)
        finally:
            if name != "model":
                archive.unlink(missing_ok=True)
    if blocked:
        raise VulnerabilityError(f"Release blocked by High or Critical findings {blocked}. See {directory}/trivy-*.json")
    return digest


def password():
    value = os.getenv("COSIGN_PASSWORD") or getpass("Cosign key password: ")
    if not value:
        raise ValueError("A nonempty key password is required")
    return value


def init_keys(keys):
    """
    Create a new Cosign key pair for signing and verifying model archives.
    """
    keys.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any((keys / f"cosign.{suffix}").exists() for suffix in ("key", "pub")):
        raise FileExistsError("Refusing to overwrite an existing key pair")
    secret = password()
    if not os.getenv("COSIGN_PASSWORD") and getpass("Confirm password: ") != secret:
        raise ValueError("Passwords differ")
    docker("run", "--rm", "--network=none", "-e", "COSIGN_PASSWORD",
           "-v", f"{keys}:/keys", "-w", "/keys", COSIGN, "generate-key-pair", password=secret)


def sign(directory, keys):
    """
    Sign the model archive with the operator's private key. The signature is detached and stored in the release directory.
    """
    private = keys / "cosign.key"
    if not private.is_file() or not (keys / "cosign.pub").is_file():
        raise FileNotFoundError("Run python gate/release.py --init-key first")
    # Sign the exact archive kind imports. A later registry push needs its own OCI signature.
    with (directory / "model.sig").open("wb") as stream:
        docker("run", "--rm", "--network=none", "-e", "COSIGN_PASSWORD",
               "-v", f"{private}:/signing.key:ro", "-v", f"{directory}:/release:ro",
               COSIGN, "sign-blob", "--key", "/signing.key", "--yes",
               "--use-signing-config=false", "--tlog-upload=false", "/release/model.tar",
               password=password(), output=stream)


def verify(directory, keys):
    """
    Offline verification relies on the operator's public key outside the release directory.
    No public transparency log entry is created or checked.
    """
    public = keys / "cosign.pub"
    if not public.is_file():
        raise FileNotFoundError(public)
    docker("run", "--rm", "--network=none", "-v", f"{public}:/trusted.pub:ro",
           "-v", f"{directory}:/release:ro", COSIGN, "verify-blob", "--key", "/trusted.pub",
           "--offline", "--insecure-ignore-tlog", "--signature", "/release/model.sig",
           "/release/model.tar")
