"""모델 연결. OpenAI와 vLLM이 같은 형식을 쓴다. 고르는 일은 models.py가 한다.

비용을 줄이려고 호출 수에 한도를 두고, 같은 요청의 답은 다시 쓴다.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

PROMPTS = Path(__file__).with_name("prompts")
MAX_OUTPUT_TOKENS = 4000
SAMPLE_TEMPERATURE = 0.3  # 같은 것을 여러 번 물을 때만 쓴다
THINK_TOKENS = 1500  # 로컬 모델이 답하기 전에 생각하는 길이

# 100만 토큰당 달러 (입력, 출력). 2026-12-25에 OpenAI 가격표에서 확인했다.
PRICES = {
    "gpt-6-luna": (0.10, 0.50),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6.2-sol": (2.00, 10.00),
}

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """이 요청만 실패했다. 다른 문장은 계속 처리할 수 있다."""


class LLMUnavailable(Exception):
    """키, 한도, 연결 문제라 더 불러도 소용없다."""


@dataclass(frozen=True)
class Reply:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class Backend(Protocol):
    model: str
    local: bool  # 이 PC에서 도는 작은 모델이면 참. 지시문을 다르게 쓴다

    def complete(
        self, system: str, user: str, name: str, schema: dict, sample: int = 0, think: bool = False
    ) -> Reply: ...


class OpenAIBackend:
    def __init__(
        self, api_key: str, model: str, base_url: str, options: dict, local: bool = False
    ):
        import openai

        self._openai = openai
        self._client = openai.OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=openai.Timeout(120, connect=5 if local else 15),
            max_retries=2,
            # 로컬 요청은 프록시나 다른 주소를 거쳐 밖으로 나가지 않게 한다.
            http_client=openai.DefaultHttpxClient(trust_env=False, follow_redirects=False)
            if local
            else None,
        )
        self.model = model
        self.local = local
        self._options = options

    def check(self) -> None:
        """서버가 켜져 있고 그 모델을 올려 두었는지 본다. 초안은 보내지 않는다."""
        try:
            names = [m.id for m in self._client.with_options(max_retries=0, timeout=5).models.list()]
        except self._openai.APIError:
            raise LLMUnavailable(
                f"로컬 모델 서버({self._client.base_url})에 연결할 수 없습니다. "
                "서버를 켜고 다시 실행해 주세요. 초안은 어디에도 보내지 않았습니다."
            ) from None
        if self.model not in names:
            raise LLMUnavailable(
                f"로컬 서버에 {self.model} 모델이 없습니다 (있는 모델: {', '.join(names) or '없음'})."
            )

    def complete(
        self, system: str, user: str, name: str, schema: dict, sample: int = 0, think: bool = False
    ) -> Reply:
        api, client, limit = self._openai, self._client, MAX_OUTPUT_TOKENS
        varied = {"temperature": SAMPLE_TEMPERATURE, "seed": sample} if sample else {}
        if think and self.local:
            client, limit = client.with_options(timeout=600), MAX_OUTPUT_TOKENS + THINK_TOKENS
            varied["extra_body"] = {
                "chat_template_kwargs": {"enable_thinking": True},
                "thinking_token_budget": THINK_TOKENS,
            }
        try:
            response = client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {"name": name, "schema": schema, "strict": True},
                },
                max_completion_tokens=limit,
                **{**self._options, **varied},
            )
        except api.BadRequestError as error:
            raise LLMError(f"모델이 요청을 거절함 ({error.code})") from None
        except api.APIError as error:
            # 원래 문구에는 키 일부가 들어 있을 수 있어 종류만 남긴다.
            raise LLMUnavailable(f"모델에 연결할 수 없음 ({type(error).__name__})") from None
        usage = response.usage
        return Reply(
            response.choices[0].message.content or "",
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
        )


@dataclass
class Usage:
    calls: int = 0
    reused: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def cost(self, model: str) -> float | None:
        if model not in PRICES:
            return None
        price_in, price_out = PRICES[model]
        return (self.input_tokens * price_in + self.output_tokens * price_out) / 1_000_000


@dataclass
class LLMClient:
    backend: Backend
    max_calls: int = 40
    # 답에는 초안 문장이 들어 있다. 폴더를 주지 않으면 실행하는 동안만 기억한다.
    cache_dir: Path | None = None
    usage: Usage = field(default_factory=Usage)
    _memory: dict[str, str] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock)  # 여러 문장이 함께 물어도 센 수가 맞게 한다

    def ask(
        self,
        prompt: str,
        user: str,
        answer_type: type[T],
        check: Callable[[T], str] = lambda answer: "",
        sample: int = 0,
        think: bool = False,
    ) -> T:
        """답의 모양과 내용을 검사하고, 틀리면 이유를 붙여 한 번만 다시 묻는다.

        sample이 0이면 늘 같은 답을, 1부터는 번호마다 조금씩 다른 답을 받는다.
        think면 로컬 모델이 길게 생각하고 답한다. 몇 배 느리다.

        check는 문제가 있으면 그 내용을, 없으면 빈 글을 돌려준다.
        """
        system = (PROMPTS / f"{prompt}.md").read_text(encoding="utf-8")
        schema = answer_type.model_json_schema()
        key = self._key(prompt, system, user, schema, sample, think)
        saved = self._load(key)
        if saved is not None:
            with self._lock:
                self.usage.reused += 1
            return answer_type.model_validate_json(saved)

        problem = ""
        for _ in range(2):
            message = user
            if problem:
                message += f"\n\n앞선 답은 다음 문제로 쓸 수 없다. 고쳐서 다시 답한다: {problem}"
            text = self._call(system, message, answer_type.__name__, schema, sample, think)
            try:
                answer = answer_type.model_validate_json(text)
            except ValidationError:
                problem = "정해진 형식이 아님"
                continue
            problem = check(answer)
            if not problem:
                self._save(key, text)
                return answer
        raise LLMError(f"모델의 답을 쓸 수 없음: {problem}")

    def _call(
        self, system: str, user: str, name: str, schema: dict, sample: int, think: bool
    ) -> str:
        with self._lock:
            if self.usage.calls >= self.max_calls:
                raise LLMUnavailable(f"호출 한도 {self.max_calls}번에 닿음")
            self.usage.calls += 1
        more = {"sample": sample} if sample else {}
        if think:
            more["think"] = True
        reply = self.backend.complete(system, user, name, schema, **more)
        with self._lock:
            self.usage.input_tokens += reply.input_tokens
            self.usage.output_tokens += reply.output_tokens
        return reply.text

    def _key(
        self, prompt: str, system: str, user: str, schema: dict, sample: int, think: bool
    ) -> str:
        parts = [self.backend.model, prompt, system, user, schema]
        parts += [SAMPLE_TEMPERATURE, sample] if sample else []
        parts += [f"think{THINK_TOKENS}"] if think else []
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()

    def _load(self, key: str) -> str | None:
        if key in self._memory:
            return self._memory[key]
        if self.cache_dir and (path := self._path(key)).exists():
            return path.read_text(encoding="utf-8")
        return None

    def _save(self, key: str, text: str) -> None:
        self._memory[key] = text
        if self.cache_dir:
            path = self._path(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def _path(self, key: str) -> Path:
        """모델마다 폴더를 나눈다."""
        folder = re.sub(r"[^\w.-]", "_", self.backend.model)
        return self.cache_dir / folder / f"{key}.json"
