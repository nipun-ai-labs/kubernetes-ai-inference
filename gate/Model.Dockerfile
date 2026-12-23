# This Dockerfile is used to build a container image that contains the pinned GGUF weights for Qwen2.5-0.5B-Instruct.

FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2 AS download
RUN apk add --no-cache curl
ARG SHA
USER 10001
RUN curl -fsSL --retry 3 --max-time 600 -o /tmp/model.gguf https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf && echo "$SHA  /tmp/model.gguf" | sha256sum -c -

# Copy only verified weights into the init image so curl and its dependencies stay in the build stage.
FROM alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2
RUN apk upgrade --no-cache
COPY --from=download /tmp/model.gguf /tmp/model.gguf
USER 10001
