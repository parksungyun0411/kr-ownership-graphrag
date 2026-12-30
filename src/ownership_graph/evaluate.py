"""채점과 통계. 질문마다 방식 4종의 답을 정답과 비교하고, 유형별 정확도와 부트스트랩 구간을 낸다.

정답 판정
- 수치(지분율, %): |예측 − 정답| ≤ max(0.3%p, 정답의 2%). 사업보고서 표가 소수 첫째·둘째 자리에서
  반올림하고, 두 출처의 기준일이 달라 생기는 작은 차이를 넘기기 위한 값이다. 측정 전에 정했다.
- 개수: 정수 일치.
- 회사 이름: 문장 끝의 '입니다'·'이다'만 떼고 정규화한 이름이 같을 때. 정답 이름을 포함하기만 한 답은
  다른 계열회사일 수 있어(씨제이 / 씨제이제일제당) 틀린 것으로 센다.

방식별 답
- A: 라우터가 낸 함수 호출을 그래프 A 에서 실행한 값
- B: 같은 함수 호출을 그래프 B(LLM 추출)에서 실행한 값
- C: RAG 답 문자열
- D: Cypher 결과 첫 행 첫 칸(고친 질의가 있으면 그 결과)
"""

from __future__ import annotations

import random
import re

from ownership_graph.names import normalize
from ownership_graph.questions import TOLERANCE_ABS, TOLERANCE_REL

_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+")
_ENDING = re.compile(r"(입니다|이다)$")
_NUMBER_ONLY = re.compile(r"[\d.,]+\s*(%|개|곳)?")
_COMPANY_LIKE = re.compile(
    r"(?=.*([가-힣]{2}|\b(Ltd|LLC|L\.P|S\.A|Inc|Corp)\b))[가-힣A-Za-z0-9&.,()㈜\s-]+", re.IGNORECASE
)
METHODS = ("A", "B", "C", "D")
TYPES = ("single", "multi", "aggregate")


def parse_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    m = _NUM.search(str(value))
    return float(m.group(0).replace(",", "")) if m else None


def is_correct(q: dict, pred) -> bool:
    gold, kind = q["gold"], q["answer_type"]
    if pred is None or gold is None:
        return False
    if kind == "number":
        p = parse_number(pred)
        return p is not None and abs(p - gold) <= max(TOLERANCE_ABS, TOLERANCE_REL * abs(gold))
    if kind == "count":
        p = parse_number(pred)
        return p is not None and float(p).is_integer() and int(p) == int(gold)
    return _ENDING.sub("", normalize(str(pred))) == normalize(str(gold))


def is_malformed(answer: str | None) -> bool:
    """RAG 답이 요청한 형식(숫자 하나, 회사 이름, '모름')이 아닌지. 채점에는 쓰지 않고 개수만 센다.

    회사 이름은 한글이 두 글자 넘게 이어지거나 해외 법인 꼴(Ltd, LLC 등)인 것으로 본다. '}', '→', '|' 같은
    기호가 섞인 답과 'fmt', 'Yes' 같은 영어 낱말·문장이 걸린다.
    """
    text = (answer or "").strip()
    return bool(text) and not (_NUMBER_ONLY.fullmatch(text) or _COMPANY_LIKE.fullmatch(text))


def call_matches(gold_call: dict, call: dict | None) -> bool:
    """라우터 진단용: 함수와 인자(정규화 이름)가 모두 같은지."""
    if not call or call.get("function") != gold_call["function"]:
        return False
    for k, v in gold_call["args"].items():
        got = call["args"].get(k)
        if isinstance(v, list):
            if not isinstance(got, list) or [normalize(x) for x in v] != [
                normalize(str(x)) for x in got
            ]:
                return False
        elif normalize(str(v)).replace("기업집단", "") != normalize(str(got or "")).replace(
            "기업집단", ""
        ):
            return False
    return True


def bootstrap_ci(values: list[float], reps: int = 10000, seed: int = 0) -> tuple[float, float]:
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(reps))
    return means[int(0.025 * reps)], means[int(0.975 * reps) - 1]


def summarize(rows: list[dict], reps: int = 10000) -> dict:
    """rows: {qid, type, correct: {A: bool, ...}} → 유형×방식 정확도, 95% 구간, 방식 간 차이 구간."""
    out = {"accuracy": {}, "paired_diff": {}}
    for t in (*TYPES, "all"):
        sub = [r for r in rows if t == "all" or r["type"] == t]
        out["accuracy"][t] = {"n": len(sub)}
        for m in METHODS:
            vals = [1.0 if r["correct"].get(m) else 0.0 for r in sub]
            lo, hi = bootstrap_ci(vals, reps)
            out["accuracy"][t][m] = {
                "acc": sum(vals) / len(vals) if vals else None,
                "ci95": [lo, hi],
            }
        for a, b in (("A", "C"), ("B", "C"), ("D", "C"), ("A", "B"), ("A", "D"), ("B", "D")):
            diffs = [
                float(bool(r["correct"].get(a))) - float(bool(r["correct"].get(b))) for r in sub
            ]
            lo, hi = bootstrap_ci(diffs, reps)
            out["paired_diff"].setdefault(t, {})[f"{a}-{b}"] = {
                "diff": sum(diffs) / len(diffs) if diffs else None,
                "ci95": [lo, hi],
                "distinguishable": bool(diffs) and (lo > 0 or hi < 0),
            }
    return out
