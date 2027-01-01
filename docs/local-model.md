# 로컬 모델 설치

초안을 외부로 보내지 않고 이 PC의 그래픽카드로 Tracer를 실행하는 방법입니다. 먼저 [실행하기](../README.md#실행하기)의 1~3번을 마칩니다.

## 준비할 것

- 메모리 16GB 이상의 NVIDIA 그래픽카드
- 디스크 여유 공간 약 25GB (vLLM 9GB, 언어 모델 11GB, 검색용 순위 모델 2GB)
- Ubuntu 24.04. Windows에서는 PowerShell에서 아래 명령으로 WSL을 설치하고, 안내에 따라 사용자 이름과 비밀번호를 정합니다.

```powershell
wsl --install -d Ubuntu-24.04
```

## 1. 설치

처음 한 번만 합니다. Ubuntu 창에서 실행합니다.

```shell
sudo apt update && sudo apt install -y curl gcc libc6-dev libpython3.12-dev
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Ubuntu 창을 새로 열고 vLLM과 모델을 내려받습니다.

```shell
uv venv --python 3.12 ~/vllm
uv pip install --python ~/vllm/bin/python vllm==0.36.0
uvx --from huggingface_hub hf download RedHatAI/Qwen3.5-9B-quantized.w4a16 --revision bc9c6d5d9bf95c1072b4c245a861d24f3848b6ea
uvx --from huggingface_hub hf download BAAI/bge-reranker-v2-m3 --revision 953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e
```

PC 메모리가 16GB라면 아래 설정도 필요합니다. 적용하려면 PowerShell에서 `wsl --shutdown`을 실행한 뒤 Ubuntu를 다시 엽니다.

```shell
echo 'vm.overcommit_memory = 1' | sudo tee /etc/sysctl.d/99-tracer.conf
```

## 2. 모델 서버 켜기

PowerShell에서 `tracer` 폴더로 이동해 실행합니다. 준비되기까지 2분쯤 걸리며, Tracer를 쓰는 동안 창을 열어 둡니다. 종료하려면 `Ctrl+C`를 누릅니다.

```powershell
wsl -d Ubuntu-24.04 -- bash scripts/serve_qwen.sh
```

## 3. Tracer 실행

`.env`의 `LLM_MODEL`이 `qwen3.5-9b`인지 확인하고, 새 PowerShell 창의 `tracer` 폴더에서 실행합니다. 화면 오른쪽 위에 `로컬 Qwen3.5-9B`가 선택되어 있으면 준비가 끝났습니다.

```powershell
uv run tracer app
```

모델 서버가 꺼져 있으면 Tracer는 대조를 멈추고 알려 줍니다. OpenAI로 대신 보내지 않습니다.
