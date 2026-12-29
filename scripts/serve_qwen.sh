#!/usr/bin/env bash
# WSL의 tracer 배포판에서 로컬 Qwen을 켠다. 끝내려면 Ctrl+C.
#   wsl -d tracer -- bash /mnt/d/tracer/scripts/serve_qwen.sh
# 그래픽카드 메모리 16GB에 맞춰 4비트로 줄인 모델(약 11GB)을 쓴다.
#
# 처음 한 번 필요한 설치 (Ubuntu 24.04)
#   sudo apt install gcc libc6-dev libpython3.12-dev
#   uv venv --python 3.12 ~/vllm && uv pip install --python ~/vllm/bin/python vllm==0.36.0
#   uvx --from huggingface_hub hf download RedHatAI/Qwen3.5-9B-quantized.w4a16
#   echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-tracer.conf   (PC 메모리가 16GB라 필요)
export HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1
exec ~/vllm/bin/vllm serve RedHatAI/Qwen3.5-9B-quantized.w4a16 \
  --revision bc9c6d5d9bf95c1072b4c245a861d24f3848b6ea \
  --served-model-name Qwen/Qwen3.5-9B \
  --host 127.0.0.1 --port 8000 \
  --language-model-only \
  --max-model-len 16384 --max-num-seqs 4 --gpu-memory-utilization 0.85
