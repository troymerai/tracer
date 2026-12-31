#!/usr/bin/env bash
# WSL의 tracer 배포판에서 로컬 Qwen과 검색용 순위 모델을 켠다. 끝내려면 Ctrl+C.
#   wsl -d tracer -- bash /mnt/d/tracer/scripts/serve_qwen.sh
# 그래픽카드 메모리 16GB에 맞춰 4비트로 줄인 모델(약 11GB)을 쓴다.
#
# 처음 한 번 필요한 설치 (Ubuntu 24.04)
#   sudo apt install gcc libc6-dev libpython3.12-dev
#   uv venv --python 3.12 ~/vllm && uv pip install --python ~/vllm/bin/python vllm==0.36.0
#   uvx --from huggingface_hub hf download RedHatAI/Qwen3.5-9B-quantized.w4a16
#   uvx --from huggingface_hub hf download BAAI/bge-reranker-v2-m3
#   echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-tracer.conf   (PC 메모리가 16GB라 필요)
export HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1
trap 'kill $(jobs -p) 2>/dev/null' EXIT
trap 'exit 0' INT TERM HUP
# 한꺼번에 14개까지만 다룬다. 20개면 글을 담을 메모리가 모자라, 읽던 것을 버리고 처음부터 다시 읽는 일이 잦다.
~/vllm/bin/vllm serve RedHatAI/Qwen3.5-9B-quantized.w4a16 \
  --revision bc9c6d5d9bf95c1072b4c245a861d24f3848b6ea \
  --served-model-name Qwen/Qwen3.5-9B \
  --host 127.0.0.1 --port 8000 \
  --language-model-only \
  --reasoning-parser qwen3 \
  --max-model-len 16384 --max-num-seqs 14 --gpu-memory-utilization 0.80 &
qwen=$!
# 순위 모델은 Qwen이 메모리를 잡은 뒤에 켠다. 순서가 바뀌면 Qwen이 한꺼번에 다룰 수 있는 글이 3분의 1로 준다.
until curl -s -o /dev/null http://127.0.0.1:8000/v1/models; do
  kill -0 $qwen 2>/dev/null || exit 1
  sleep 2
done
~/vllm/bin/python "$(dirname "$0")/rerank_server.py" &
wait $qwen
