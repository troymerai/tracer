"""검색 후보에 점수를 매기는 작은 서버. serve_qwen.sh가 함께 켠다.

POST {"query": "…", "passages": ["…", …]} -> [점수, …]
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

MODEL = "BAAI/bge-reranker-v2-m3"
REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
BATCH, MAX_TOKENS = 16, 640

tokenizer = AutoTokenizer.from_pretrained(MODEL, revision=REVISION)
model = AutoModelForSequenceClassification.from_pretrained(MODEL, revision=REVISION, dtype=torch.float16)
model = model.cuda().eval()
lock = threading.Lock()


def score(query: str, passages: list[str]) -> list[float]:
    scores = [0.0] * len(passages)
    # 한 묶음은 가장 긴 글에 길이를 맞춘다. 비슷한 길이끼리 묶어야 빈칸을 덜 읽는다
    order = sorted(range(len(passages)), key=lambda i: len(passages[i]))
    with lock, torch.no_grad():
        for start in range(0, len(order), BATCH):
            places = order[start : start + BATCH]
            pairs = [[query, passages[i]] for i in places]
            batch = tokenizer(
                pairs, padding=True, truncation=True, max_length=MAX_TOKENS, return_tensors="pt"
            )
            for i, value in zip(places, model(**batch.to("cuda")).logits.view(-1).float().tolist(), strict=True):
                scores[i] = value
        torch.cuda.empty_cache()  # 언어 모델과 메모리를 나눠 쓴다
    return scores


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:  # 초안 문장을 남기지 않는다
        pass

    def do_GET(self) -> None:
        self._answer({"model": MODEL})

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self._answer(score(asked["query"], asked["passages"]))

    def _answer(self, value) -> None:
        body = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    print("순위 모델 준비됨", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 8001), Handler).serve_forever()
