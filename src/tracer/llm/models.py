"""고를 수 있는 모델 목록. 명령줄과 나중에 만들 화면이 함께 쓴다."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from tracer.config import ConfigError, read_setting
from tracer.llm.client import OpenAIBackend


@dataclass(frozen=True)
class ModelChoice:
    name: str  # --model과 LLM_MODEL에 적는 이름
    label: str
    local: bool

    @property
    def notice(self) -> str:
        if self.local:
            return f"{self.label}: 초안이 이 PC 밖으로 나가지 않습니다"
        return f"{self.label}: 초안 문장과 관련 공시 일부가 OpenAI로 전송됩니다"


CHOICES = {
    c.name: c
    for c in (
        ModelChoice("gpt-6-luna", "OpenAI gpt-6-luna", local=False),
        ModelChoice("qwen3.5-9b", "로컬 Qwen3.5-9B", local=True),
    )
}
DEFAULT = "qwen3.5-9b"
OPENAI_URL = "https://api.openai.com/v1"
# localhost라고 적으면 Windows는 IPv6 주소(::1)부터 두드리고, 거절을 확인하는 데 2초를 쓴다. 연결할 때마다 그렇다.
LOCAL_URL = "http://127.0.0.1:8000/v1"
LOCAL_MODEL = "Qwen/Qwen3.5-9B"


def choose(name: str = "") -> ModelChoice:
    name = name or read_setting("LLM_MODEL", DEFAULT)
    if name.lower() not in CHOICES:
        raise ConfigError(f"고를 수 없는 모델입니다: {name} (가능: {', '.join(CHOICES)})")
    return CHOICES[name.lower()]


def connect(choice: ModelChoice) -> OpenAIBackend:
    """고른 모델에만 연결한다. 안 되면 오류를 내고, 다른 모델로 바꾸지 않는다."""
    if choice.local:
        url = read_setting("LOCAL_LLM_URL", LOCAL_URL)
        if urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ConfigError("LOCAL_LLM_URL은 이 PC의 주소(localhost)여야 합니다.")
        # 실제 키 대신 아무 글이나 넣는다. OpenAI 키는 이쪽으로 보내지 않는다.
        backend = OpenAIBackend(
            "local",
            read_setting("LOCAL_LLM_MODEL", LOCAL_MODEL),
            url,
            {
                "temperature": 0,
                "extra_body": {"chat_template_kwargs": {"enable_thinking": False}},
            },
            local=True,
        )
        backend.check()
        return backend
    key = read_setting("OPENAI_API_KEY")
    if not key:
        raise ConfigError(".env 파일에 OPENAI_API_KEY가 없습니다.")
    # 생각하는 데 쓴 토큰도 요금에 들어가서 낮게 시작한다.
    options = {"store": False, "reasoning_effort": read_setting("LLM_EFFORT", "low")}
    return OpenAIBackend(key, choice.name, OPENAI_URL, options)
