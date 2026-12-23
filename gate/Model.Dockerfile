FROM curlimages/curl:8.12.1@sha256:94e9e444bcba979c2ea12e27ae39bee4cd10bc7041a472c4727a558e213744e6
ARG SHA
RUN curl -fsSL --retry 3 --max-time 600 -o /tmp/model.gguf https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf && echo "$SHA  /tmp/model.gguf" | sha256sum -c -
