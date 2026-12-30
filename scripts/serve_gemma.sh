#!/usr/bin/env bash
# WSL의 tracer 배포판에서 채점관으로 쓰는 Gemma를 켠다. Qwen과 함께 켤 수 없다(그래픽카드 메모리 16GB).
#   wsl -d tracer -- bash /mnt/d/tracer/scripts/serve_gemma.sh
# 보통은 uv run python -m eval.quality 가 알아서 바꿔 켠다.
#
# 처음 한 번: uvx --from huggingface_hub hf download google/gemma-4-12B-it-qat-w4a16-ct
export HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1
exec ~/vllm/bin/vllm serve google/gemma-4-12B-it-qat-w4a16-ct \
  --served-model-name google/gemma-4-12B-it \
  --host 127.0.0.1 --port 8000 \
  --language-model-only \
  --max-model-len 16384 --max-num-seqs 8 --gpu-memory-utilization 0.85
