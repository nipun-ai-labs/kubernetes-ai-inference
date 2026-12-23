# This Dockerfile is used to provide a runtime environment using llama.cpp for the pinned GGUF weights for Qwen2.5-0.5B-Instruct.

FROM ghcr.io/ggml-org/llama.cpp:server@sha256:f023d5250214d4f28efa3edba6d095d8fe60cd8717d18f195135bf51827c4170 AS upstream
# Keep the tested server binaries, with only their runtime dependencies.
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends libgomp1 libssl3t64 libstdc++6 && rm -rf /var/lib/apt/lists/*
# The server runs directly and does not use Ubuntu's bundled Pebble supervisor.
RUN rm -f /usr/bin/pebble
COPY --from=upstream /app /app
WORKDIR /app
ENV LD_LIBRARY_PATH=/app
USER 10001
RUN /app/llama-server --version
ENTRYPOINT ["/app/llama-server"]
