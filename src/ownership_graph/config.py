"""환경 변수 설정. 키는 코드·저장소에 두지 않고 ``.env`` (커밋 제외)에서 읽는다."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
# 요청 URL에 인증키가 들어가므로 httpx 의 요청 로그를 끈다
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    service_key: str = field(default_factory=lambda: _env("DATA_GO_KR_SERVICE_KEY"))
    dart_key: str = field(default_factory=lambda: _env("OPENDART_API_KEY"))
    ftc_base: str = field(
        default_factory=lambda: _env("FTC_API_BASE", "https://apis.data.go.kr/1130000")
    )
    dart_base: str = field(
        default_factory=lambda: _env("DART_API_BASE", "https://opendart.fss.or.kr/api")
    )
    # DART 한도(키당 일 20,000건)는 다른 측정과 나눠 쓴다. 이 저장소 몫은 하루 400건.
    dart_daily_budget: int = field(default_factory=lambda: int(_env("DART_DAILY_BUDGET", "400")))
    # 공정위 API는 API별 일 10,000건(개발계정).
    ftc_daily_budget: int = field(default_factory=lambda: int(_env("FTC_DAILY_BUDGET", "9000")))
    calls_per_second: float = field(default_factory=lambda: float(_env("CALLS_PER_SECOND", "4")))
    present_ym: str = field(default_factory=lambda: _env("PRESENT_YM", "202605"))
    bsns_year: str = field(default_factory=lambda: _env("BSNS_YEAR", "2025"))
    state_dir: Path = field(default_factory=lambda: Path(_env("STATE_DIR", ".state")))
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def text_dir(self) -> Path:
        return self.data_dir / "text"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"
