# Tracer

기업 보고서 초안을 DART 공시와 대조해, 틀린 숫자와 근거 원문을 함께 보여 주는 프로그램입니다. 숫자 비교와 계산은 LLM이 아니라 코드가 처리하고, 공시에서 확인할 수 없는 내용은 확인할 수 없다고 알려 줍니다.

<a href="docs/images/review.png"><img src="docs/images/review.png" width="49%" alt="초안의 영업이익률 16.3%가 공시로 계산한 14.29%와 다르다고 표시하고, 손익계산서의 근거 칸을 강조한 화면"></a>
<a href="docs/images/chat.png"><img src="docs/images/chat.png" width="49%" alt="연도별 영업이익률을 표로 보여 주고, 원재료를 묻는 질문에 공시 원문과 함께 답한 채팅 화면"></a>

<sub>왼쪽은 초안 대조, 오른쪽은 공시에 질문하기 화면입니다. 초안은 시연용으로 작성한 글입니다.</sub>

## 주요 기능

- **초안 대조**: 글을 붙여 넣거나 PDF, Word, 한글 파일을 올리면 회사를 찾아 최근 3년 치 공시를 받고, 문장과 표를 하나씩 확인합니다. 숫자가 다르면 올바른 값과 계산식, 추정 원인을 함께 보여 줍니다.
- **공시에 질문하기**: "최근 3개년 매출과 영업이익률 알려줘", "주요 원재료는 뭐야?" 같은 질문에 공시를 근거로 답하고 해당 원문을 엽니다. 확실하지 않은 답에는 따로 표시를 남깁니다.

## 아키텍처

PC 한 대에서 실행되며, 로컬 모델을 쓰면 초안이 외부로 전송되지 않습니다. OpenAI 모델을 선택하면 초안 문장과 관련 공시 일부가 OpenAI로 전송됩니다.

![초안에서 회사를 찾아 DART 공시를 받고, 근거를 검색해 숫자를 비교한 뒤 문장별 판정과 공시 원문을 보여 주는 현재 구조](docs/images/architecture-now.svg)

아래는 여러 사람이 쓸 수 있도록 로그인, 작업 대기열, 사용자별 결과 저장을 더한 배포 계획입니다. 아직 구현하지 않았습니다.

![초대받은 사용자가 이메일로 로그인해 PC 한 대에서 실행되는 Tracer를 순서대로 사용하는 배포 계획](docs/images/architecture-plan.svg)

## 기술 스택

- **서버와 저장소**: Python 3.12, FastAPI, SQLite
- **모델**: Qwen3.5-9B(vLLM), OpenAI gpt-6-luna(선택)
- **검색**: BM25, Kiwi 형태소 분석기, bge-reranker-v2-m3
- **문서 읽기**: pdfplumber, RapidOCR

## 정확도

| 평가 항목 | 문항 수 | 정확도 |
| --- | ---: | ---: |
| 초안 대조 (로컬 Qwen3.5-9B) | 202 | 95% |
| 초안 대조 (OpenAI gpt-6-luna) | 202 | 93% |
| 초안 대조: 새로운 회사 10곳 (로컬 Qwen3.5-9B) | 129 | 91% |
| 공시 질문: 재무 수치 | 40 | 100% |
| 공시 질문: 서술형 | 108 | 90~92% |
| 공시 질문: 답이 없으면 모른다고 답변 | 16 | 94% |

- 평가 문항과 정답은 AI(Claude)가 공시를 바탕으로 작성했으며, 사람이 하나씩 검수하지는 않았습니다.
- 새로운 회사 10곳의 문장은 개선이 끝난 뒤 처음 평가했습니다. 나머지 항목에는 개선 과정에서 참고한 문항이 일부 있습니다.
- 공시 질문은 로컬 모델로 평가했습니다. OpenAI 모델과 공시 질문의 정확도는 최근 개선 이전 버전의 결과입니다.

평가 방법과 전체 결과는 [평가 기록](eval/results/README.md)에 있습니다.

## 처리 속도

| 작업 | 개선 전 | 개선 후 |
| --- | ---: | ---: |
| 초안 20문장, 첫 결과 표시 | 63.7초 | 0.2초 |
| 초안 20문장, 전체 완료 | 63.7초 | 52.4초 |
| 공시 질문: 재무 수치 | 2.1초 | 0.06초 |
| 공시 질문: 서술형 | 6.8초 | 4.7초 |
| 새 회사의 3년 치 공시 수집 | 22.7초 | 12.2초 |

RTX 5080 16GB PC에서 로컬 모델로 측정한 중앙값입니다. 원인과 개선 과정은 [속도 개선 기록](docs/speed.md)에 있습니다.

## 실행하기

Windows 11의 PowerShell 기준입니다. 시작하기 전에 두 가지를 준비합니다.

- [OpenDART](https://opendart.fss.or.kr) 인증키 (무료)
- [OpenAI API 키](https://platform.openai.com/api-keys) 또는 메모리 16GB 이상의 NVIDIA 그래픽카드

**1. Git과 uv 설치**

이미 설치했다면 건너뜁니다. 설치한 뒤에는 PowerShell을 새로 엽니다. Python은 uv가 알아서 준비합니다.

```powershell
winget install --id Git.Git -e
winget install --id astral-sh.uv -e
```

**2. 내려받기**

```powershell
git clone https://github.com/troymerai/tracer.git
cd tracer
cp .env.example .env
notepad .env
```

**3. 설정**

메모장에 열린 `.env`에서 아래 항목을 채우고 저장합니다. 로컬 모델을 쓰려면 `LLM_MODEL`은 `qwen3.5-9b` 그대로 두고 `DART_API_KEY`만 바꿉니다.

```ini
DART_API_KEY=발급받은_OpenDART_인증키
LLM_MODEL=gpt-6-luna
OPENAI_API_KEY=발급받은_OpenAI_키
```

**4. 실행**

```powershell
uv run tracer app
```

처음 실행하면 필요한 패키지(설치 용량 약 700MB)를 내려받은 뒤 브라우저에서 `http://localhost:8600`이 열립니다. 초안을 붙여 넣거나 회사를 검색하면 공시를 내려받습니다. 종료하려면 PowerShell에서 `Ctrl+C`를 누릅니다.

<details>
<summary>로컬 모델로 실행하기</summary>

로컬 모델은 Linux나 WSL(Ubuntu 24.04)에서 실행합니다. [serve_qwen.sh](scripts/serve_qwen.sh) 맨 위에 적힌 설치 명령을 한 번 실행한 다음, `tracer` 폴더에서 모델 서버를 켜 둔 채로 4번을 실행합니다.

```shell
bash scripts/serve_qwen.sh
```

</details>

<details>
<summary>테스트 실행하기</summary>

```powershell
uv run python -m pytest
```

</details>

## 한계

- 금융회사, 재무제표를 원화로 작성하지 않는 회사, 최근 결산월을 바꾼 회사는 지원하지 않습니다.
- 한 사람이 자신의 PC에서 사용하는 프로그램이며, 다른 기기에서는 접속할 수 없습니다.
- 필요한 표를 찾지 못하거나 잘못 읽는 경우가 있고, 판정은 맞지만 설명이 다른 항목을 가리키는 경우도 일부 남아 있습니다.
