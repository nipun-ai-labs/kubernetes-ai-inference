"""Run explicitly with python -m gate.test_cosign using Docker Desktop."""
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch
from gate.security import init_keys, sign, verify


def test_round_trip():
    with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, COSIGN_PASSWORD=secrets.token_urlsafe()):
        keys = Path(temp) / "keys"
        release = Path(temp) / "release"
        release.mkdir()
        init_keys(keys)
        archive = release / "model.tar"
        archive.write_bytes(b"test archive")
        sign(release, keys)
        verify(release, keys)
        archive.write_bytes(b"modified")
        try:
            verify(release, keys)
        except subprocess.CalledProcessError:
            print("Modified archive rejected")
        else:
            raise AssertionError("Modified archive accepted")


if __name__ == "__main__":
    test_round_trip()
