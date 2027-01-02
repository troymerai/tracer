#!/usr/bin/env bash
# WSL의 tracer 배포판에서 로컬 Qwen과 검색용 순위 모델을 켠다. 끝내려면 Ctrl+C.
#   wsl -d tracer -- bash /mnt/d/tracer/scripts/serve_qwen.sh
# 그래픽카드 메모리 16GB에 맞춰 4비트로 줄인 모델(약 11GB)을 쓴다.
# 처음 한 번 필요한 설치는 docs/local-model.md에 있다.
export HF_HUB_OFFLINE=1 VLLM_NO_USAGE_STATS=1 DO_NOT_TRACK=1
trap 'kill $(jobs -p) 2>/dev/null' EXIT
trap 'exit 0' INT TERM HUP
# 체험판이 켤 때는 --leash를 붙인다. 체험판이 입력을 닫거나 갑자기 죽으면 모델도 함께 끝나 그래픽카드를 비운다.
if [ "$1" = --leash ]; then
  exec 3<&0
  { cat <&3 > /dev/null; kill $$; } &
fi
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
