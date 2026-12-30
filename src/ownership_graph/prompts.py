"""LLM 프롬프트와 출력 파싱. Kaggle 커널(``llm_stages``)과 로컬 채점이 같은 정의를 쓴다.

모든 단계에서 같은 모델(Qwen3-4B-Instruct-2507)을 쓰고, 출력은 JSON 스키마로 제한한다. RAG 답변 단계만 스키마 없이 받는다.
"""

from __future__ import annotations

import json
import re

# ---------------------------------------------------------------- 질문 문장 다듬기
PHRASE_SYSTEM = "너는 한국어 질문 문장을 다듬는 편집자다."
PHRASE_USER = """아래 질문을 뜻이 같은 자연스러운 한국어 질문 한 문장으로 바꿔라.
- 회사 이름과 기업집단 이름은 글자 하나 바꾸지 말고 그대로 써라.
- 괄호 안의 계산 방법 설명이 있으면 뜻을 유지해서 문장에 녹여라.
- 새로운 정보나 힌트를 더하지 마라.

질문: {question}"""
PHRASE_SCHEMA = {
    "type": "object",
    "properties": {"question": {"type": "string", "maxLength": 300}},
    "required": ["question"],
}

# ---------------------------------------------------------------- B: 지분 관계 추출
EXTRACT_SYSTEM = "너는 한국 기업 공시 문서에서 회사 간 지분 보유 관계를 뽑는 도구다."
EXTRACT_USER = """아래는 한 회사의 사업보고서 일부다. 맨 윗줄 대괄호는 어느 회사 보고서의 어느 장인지 알려 준다.
이 글에서 '누가 어느 회사의 지분을 몇 % 가지고 있는지'를 모두 뽑아라.

- holder: 지분을 가진 회사, company: 지분이 있는 회사(출자를 받은 회사), ratio: 기말 지분율(%, 숫자)
- 회사 이름은 글에 적힌 그대로 쓴다.
- 합계(계, 합계) 행이나 열은 뽑지 않는다. 지분율이 비었거나 0이면 뽑지 않는다.
- 글에 지분율이 나오지 않으면 빈 목록을 낸다. 글에 없는 관계를 지어내지 않는다.

{text}"""
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "edges": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "holder": {"type": "string"},
                    "company": {"type": "string"},
                    "ratio": {"type": "number"},
                },
                "required": ["holder", "company", "ratio"],
            },
        }
    },
    "required": ["edges"],
}

# ---------------------------------------------------------------- A·B: 질문 → 그래프 함수 호출
FUNCTIONS = {
    "direct_stake": ("holder, company", "holder가 company 지분을 직접 몇 % 가졌는지"),
    "largest_holder": ("company", "company의 지분을 가장 많이 가진 계열회사"),
    "effective_stake": (
        "holder, company",
        "holder가 company에 대해 갖는 실효 지분율(모든 출자 경로의 지분율 곱의 합)",
    ),
    "stake_via": ("path", "path=[출발 회사, 중간 회사, 도착 회사] 한 경로의 간접 지분율(곱)"),
    "path_count": ("holder, company", "holder에서 company까지 출자로 이어지는 경로 수"),
    "top_of_chain": (
        "company",
        "company에서 최대주주 계열회사를 계속 따라 올라가 마지막에 닿는 회사",
    ),
    "total_affiliate_stake": ("company", "계열회사들이 가진 company 지분율의 합"),
    "holdings_count": ("holder", "holder가 직접 지분을 가진 같은 집단 계열회사 수"),
    "cycle_count": ("group", "group 기업집단의 순환출자 고리 수"),
    "most_investing_listed": ("group", "group 기업집단 상장사 중 가장 많은 계열회사에 출자한 회사"),
}
ROUTE_SYSTEM = "너는 질문을 지분 그래프 조회 함수 호출 하나로 바꾸는 도구다."
ROUTE_USER = """쓸 수 있는 함수(인자: 설명):
{functions}

질문에 답하는 함수 하나를 고르고 그 함수의 인자만 채워라. 회사 이름과 기업집단 이름은 질문에 적힌 그대로 쓴다.

질문: {question}"""
# 회사·집단 이름 한 칸. 길이를 막아 두지 않으면 따옴표를 닫지 못한 출력이 한도까지 이어진다
NAME = {"type": "string", "maxLength": 40}
# 함수마다 그 함수의 인자만 받는다. 모든 인자를 한 객체에 필수로 두면 모델이 쓰지 않는 칸에 회사 이름을 넣거나
# 객체를 일찍 닫으려다 문자열을 못 닫는다(개발용 질문 60문항 중 라우터 실패 44건, reports/BUILD_LOG.md 6번)
ROUTE_SCHEMA = {
    "anyOf": [
        {
            "type": "object",
            "properties": {
                "function": {"const": name},
                **{
                    a: {"type": "array", "items": NAME, "minItems": 3, "maxItems": 3}
                    if a == "path"
                    else NAME
                    for a in args.split(", ")
                },
            },
            "required": ["function", *args.split(", ")],
            "additionalProperties": False,
        }
        for name, (args, _) in FUNCTIONS.items()
    ]
}

# ---------------------------------------------------------------- C: vanilla RAG
RAG_SYSTEM = "너는 주어진 공시 자료만 근거로 질문에 답하는 도우미다."
RAG_USER = """자료:
{context}

질문: {question}

자료만 근거로 답하라. 계산이 필요하면 풀이를 적고 계산하라."""
# 풀이와 답을 한 JSON 으로 받으면 풀이를 못 닫거나(k1 60문항 중 14) 답 칸에 'fmt', '}%' 같은 조각이 들어간다
# (k2 첫 실행 최종 16, 개발용 10). 그래서 스키마 없이 풀이를 받고, 이어서 답만 한 번 더 묻는다
RAG_ANSWER = """위 풀이의 결론만 한 줄로 써라. 지분율이면 % 단위 숫자만, 개수면 정수만, 회사면 회사 이름만 쓴다.
자료로 알 수 없으면 "모름"이라고 쓴다. 설명은 붙이지 않는다."""


def short_answer(text: str) -> str | None:
    """RAG 답의 첫 줄에서 '답:' 과 따옴표·굵은 글씨 표시를 뗀다."""
    line = next((x for x in (text or "").splitlines() if x.strip()), "")
    return re.sub(r"^\W*답\s*[:：]\s*", "", line).strip(" \"'*`") or None


# ---------------------------------------------------------------- D: Text2Cypher (Kùzu)
CYPHER_SYSTEM = "너는 질문을 Kùzu 그래프 데이터베이스의 Cypher 질의 하나로 바꾸는 도구다."
CYPHER_SCHEMA_DOC = """스키마
- 노드 Company(name STRING, grp STRING, listed BOOLEAN)
  name: 회사 이름(질문에 나온 표기와 같다), grp: 기업집단 이름, listed: 상장 여부
- 관계 (:Company)-[:OWNS {ratio DOUBLE}]->(:Company)
  앞 회사가 뒤 회사의 보통주를 ratio % 가진다. 같은 기업집단 국내 계열회사끼리만 있다.

Kùzu 문법 메모
- 가변 길이 경로: MATCH p = (a:Company)-[:OWNS* ACYCLIC 1..8]->(b:Company)
  ACYCLIC 은 같은 노드를 두 번 지나지 않는 경로만 센다.
- 경로의 관계 목록: rels(p), 노드 목록: nodes(p), 리스트 함수: list_transform(l, x -> ...), list_product(l)
- 집계: count(*), sum(x), max(x), ORDER BY ... DESC LIMIT 1

예시
질문: 갑회사는 을회사 지분을 몇 % 가지고 있습니까?
MATCH (a:Company {name: '갑회사'})-[r:OWNS]->(b:Company {name: '을회사'}) RETURN r.ratio
질문: 병그룹 상장 계열회사 수는?
MATCH (c:Company {grp: '병그룹', listed: true}) RETURN count(*)
질문: 갑회사에서 정회사로 가는 출자 경로마다 거치는 회사 수는?
MATCH p = (a:Company {name: '갑회사'})-[:OWNS* ACYCLIC 1..8]->(b:Company {name: '정회사'}) RETURN length(p)"""
CYPHER_USER = """{schema}

질문: {question}

질의 하나만 써라. 결과의 첫 행 첫 칸이 답이 되게 RETURN 하라."""
CYPHER_REPAIR = """앞의 질의가 실행되지 않았다.
질의: {cypher}
오류: {error}
고친 질의 하나만 써라."""
CYPHER_SCHEMA = {
    "type": "object",
    "properties": {"cypher": {"type": "string"}},
    "required": ["cypher"],
}


def functions_doc() -> str:
    return "\n".join(f"- {name}({args}): {desc}" for name, (args, desc) in FUNCTIONS.items())


def chat(system: str, user: str) -> list[dict]:
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_json(text: str) -> dict | None:
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        m = re.search(r"\{.*\}", text or "", re.S)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return obj if isinstance(obj, dict) else None


_EDGE = re.compile(
    r'\{\s*"holder"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"company"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,'
    r'\s*"ratio"\s*:\s*(-?\d+(?:\.\d+)?)\s*\}'
)


def parse_edges(text: str) -> tuple[list[dict] | None, bool]:
    """추출 출력 → (엣지 목록, 잘려서 일부만 살렸는지). 출력 한도에 걸려 JSON 이 끊기면 완결된 항목만 살린다."""
    obj = parse_json(text)
    if obj is not None and isinstance(obj.get("edges"), list):
        return obj["edges"], False
    found = [
        {"holder": json.loads(f'"{h}"'), "company": json.loads(f'"{c}"'), "ratio": float(r)}
        for h, c, r in _EDGE.findall(text or "")
    ]
    return (found, True) if found else (None, False)


def route_to_call(obj: dict | None) -> dict | None:
    """라우터 출력 → {function, args}. 함수 정의에 없는 인자는 버린다."""
    if not obj or obj.get("function") not in FUNCTIONS:
        return None
    fn = obj["function"]
    names = [a.strip() for a in FUNCTIONS[fn][0].split(",")]
    return {"function": fn, "args": {k: obj.get(k) for k in names}}
