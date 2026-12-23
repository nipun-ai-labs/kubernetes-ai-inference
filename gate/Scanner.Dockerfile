# This Dockerfile is used to build the scanning environment using modelaudit to verify the pinned GGUF weights for Qwen2.5-0.5B-Instruct.

FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
# Keep Python 3.12 and use the distribution's patched system libraries.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3-venv ca-certificates libstdc++6 && rm -rf /var/lib/apt/lists/* && rm -f /usr/bin/pebble
ENV PATH="/opt/scan/bin:${PATH}"
RUN python3 -m venv /opt/scan && pip install --no-cache-dir modelaudit==0.3.3 && pip check
ENV HOME=/tmp
