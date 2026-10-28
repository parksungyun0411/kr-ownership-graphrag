"""호출 장부. API별·KST 날짜별 호출 수를 ``.state/calls.json`` 에 남기고 하루 상한에서 멈춘다.

호출 직전에 세고 바로 파일에 쓴다. 실패한 호출도 한도를 쓰므로 똑같이 센다.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

KST = timezone(timedelta(hours=9))


class BudgetExhausted(RuntimeError):
    """하루 호출 상한 도달. 다음 날(KST) 같은 명령으로 이어 받는다."""


def kst_today() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


class CallLedger:
    def __init__(self, path: Path, budgets: dict[str, int], today=kst_today):
        self.path = Path(path)
        self.budgets = budgets
        self._today = today

    def _load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {}

    def used(self, api: str, day: str | None = None) -> int:
        return self._load().get(day or self._today(), {}).get(api, 0)

    def charge(self, api: str) -> int:
        """한 건을 기록하고 오늘 누적을 돌려준다. 상한에 닿았으면 기록하지 않고 멈춘다.

        상한은 API 이름의 앞부분(``dart``, ``ftc``)으로 묶는다. ``dart.document`` 와
        ``dart.list`` 는 같은 DART 키 한도를 쓴다.
        """
        group = api.split(".")[0]
        data = self._load()
        day = data.setdefault(self._today(), {})
        group_used = sum(v for k, v in day.items() if k.split(".")[0] == group)
        limit = self.budgets.get(group)
        if limit is not None and group_used >= limit:
            raise BudgetExhausted(f"{group} 오늘 상한 {limit}건 도달 (KST {self._today()})")
        day[api] = day.get(api, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
        )
        tmp.replace(self.path)
        return group_used + 1

    def summary(self) -> dict:
        return self._load()
