"""지분 그래프 위의 정답 계산. 정답(gold)은 이 모듈로만 만든다.

그래프는 ``networkx.DiGraph``. 노드 키는 정규화한 회사 이름(``names.normalize``), 노드 속성
``name`` 에 표시용 이름을 둔다. 엣지 holder → company 의 속성 ``ratio`` 는 보통주 지분율(%)이다.

- 직접 지분: 엣지 하나의 지분율. 엣지가 없으면 0.
- 실효 지분: holder 에서 company 로 가는 모든 단순 경로에 대해 경로 위 지분율(비율)의 곱을 더한 값.
  단순 경로만 세므로 순환출자가 있어도 같은 회사를 두 번 지나는 경로는 넣지 않는다.
- 최대주주 계열회사: company 로 들어오는 엣지 중 지분율이 가장 큰 holder. 같으면 이름순.
- 순환출자 고리: 그래프의 단순 사이클. 길이 2(상호출자)도 고리로 센다.
- 경로나 고리가 MAX_ENUM 개를 넘으면 답을 내지 않는다(None). 잘못 뽑은 엣지가 많은 그래프 B 에서는
  고리가 수십만 개를 넘어 계산이 끝나지 않는다(현대자동차: DART 그래프 4개, 그래프 B 30만 개 이상).
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice

import networkx as nx

from ownership_graph.names import display_name, normalize

MAX_PATH_LEN = 8
MAX_ENUM = 10_000


def build_graph(edges: Iterable[dict]) -> nx.DiGraph:
    """edges: {holder, company, ratio[, group]} 목록. 같은 쌍이 여러 번 오면 지분율을 더한다."""
    g = nx.DiGraph()
    for e in edges:
        h, c = normalize(e["holder"]), normalize(e["company"])
        if not h or not c or h == c:
            continue
        for key, raw in ((h, e["holder"]), (c, e["company"])):
            if key not in g:
                g.add_node(key, name=display_name(raw), group=e.get("group"))
        ratio = float(e["ratio"])
        if g.has_edge(h, c):
            g[h][c]["ratio"] += ratio
        else:
            g.add_edge(h, c, ratio=ratio)
    return g


def node(g: nx.DiGraph, name: str) -> str | None:
    key = normalize(name)
    return key if key in g else None


def display(g: nx.DiGraph, key: str) -> str:
    return g.nodes[key].get("name", key)


def direct_stake(g: nx.DiGraph, holder: str, company: str) -> float | None:
    h, c = node(g, holder), node(g, company)
    if h is None or c is None:
        return None
    return g[h][c]["ratio"] if g.has_edge(h, c) else 0.0


def ownership_paths(
    g: nx.DiGraph, holder: str, company: str, max_len: int = MAX_PATH_LEN
) -> list[list[str]] | None:
    h, c = node(g, holder), node(g, company)
    if h is None or c is None:
        return None
    if h == c:
        return []
    paths = list(islice(nx.all_simple_paths(g, h, c, cutoff=max_len), MAX_ENUM + 1))
    return None if len(paths) > MAX_ENUM else sorted(paths, key=lambda p: (len(p), p))


def path_product(g: nx.DiGraph, path: list[str]) -> float:
    prod = 1.0
    for a, b in zip(path, path[1:], strict=False):
        prod *= g[a][b]["ratio"] / 100.0
    return prod * 100.0


def effective_stake(
    g: nx.DiGraph, holder: str, company: str, max_len: int = MAX_PATH_LEN
) -> float | None:
    paths = ownership_paths(g, holder, company, max_len)
    if paths is None:
        return None
    return sum(path_product(g, p) for p in paths)


def stake_via(g: nx.DiGraph, names: list[str]) -> float | None:
    """지정한 경로(holder → 중간 회사들 → company) 하나의 간접 지분. 경로가 끊기면 0."""
    keys = [node(g, n) for n in names]
    if any(k is None for k in keys):
        return None
    if any(not g.has_edge(a, b) for a, b in zip(keys, keys[1:], strict=False)):
        return 0.0
    return path_product(g, keys)


def largest_holder(g: nx.DiGraph, company: str) -> str | None:
    c = node(g, company)
    if c is None or g.in_degree(c) == 0:
        return None
    best = max(g.in_edges(c, data="ratio"), key=lambda e: (e[2], _neg(e[0])))
    return best[0]


def _neg(key: str) -> tuple:
    # 지분율이 같을 때 이름 사전순으로 앞선 쪽을 고르기 위한 정렬 키
    return tuple(-ord(ch) for ch in key)


def top_of_chain(g: nx.DiGraph, company: str) -> str | None:
    """최대주주 계열회사를 따라 올라가 더 올라갈 곳이 없거나 이미 지난 회사에 닿으면 멈춘 곳."""
    c = node(g, company)
    if c is None:
        return None
    seen = [c]
    cur = c
    while True:
        up = largest_holder(g, cur)
        if up is None or up in seen:
            return cur
        seen.append(up)
        cur = up


def total_affiliate_stake(g: nx.DiGraph, company: str) -> float | None:
    c = node(g, company)
    if c is None:
        return None
    return sum(r for _, _, r in g.in_edges(c, data="ratio"))


def holdings_count(g: nx.DiGraph, holder: str) -> int | None:
    h = node(g, holder)
    return None if h is None else g.out_degree(h)


def cycles(g: nx.DiGraph, members: Iterable[str] | None = None) -> list[tuple[str, ...]]:
    """단순 사이클 목록. 각 고리는 가장 작은 키에서 시작하도록 돌려 같은 고리를 한 번만 센다."""
    sub = g.subgraph(members) if members is not None else g
    out = set()
    for cyc in nx.simple_cycles(sub):
        i = cyc.index(min(cyc))
        out.add(tuple(cyc[i:] + cyc[:i]))
    return sorted(out, key=lambda c: (len(c), c))


def most_investing(g: nx.DiGraph, members: Iterable[str]) -> str | None:
    """members 중 직접 출자한 회사(같은 members 안) 수가 가장 많은 회사. 같으면 이름순."""
    ms = set(members)
    scores = [(sum(1 for t in g.successors(m) if t in ms), m) for m in ms if m in g]
    if not scores:
        return None
    best = max(scores, key=lambda s: (s[0], _neg(s[1])))
    return best[1] if best[0] > 0 else None


def execute_call(g: nx.DiGraph, call: dict | None, group_of: dict[str, str], listed: set[str]):
    """질문 유형별 함수 호출 하나를 그래프에서 실행한다. 이름을 못 찾거나 인자가 비면 None.

    group_of, listed 는 정규화 키 기준. A·B 방식이 같은 호출을 각자의 그래프에서 실행한다.
    """
    if not call:
        return None
    fn, a = call["function"], call.get("args") or {}
    try:
        if fn == "direct_stake":
            return direct_stake(g, a["holder"], a["company"])
        if fn == "largest_holder":
            k = largest_holder(g, a["company"])
            return None if k is None else display(g, k)
        if fn == "effective_stake":
            return effective_stake(g, a["holder"], a["company"])
        if fn == "stake_via":
            return stake_via(g, list(a["path"] or []))
        if fn == "path_count":
            paths = ownership_paths(g, a["holder"], a["company"])
            return None if paths is None else len(paths)
        if fn == "top_of_chain":
            k = top_of_chain(g, a["company"])
            return None if k is None else display(g, k)
        if fn == "total_affiliate_stake":
            return total_affiliate_stake(g, a["company"])
        if fn == "holdings_count":
            return holdings_count(g, a["holder"])
        members = [
            n for n in g if group_of.get(n) == normalize_group(a.get("group") or "", group_of)
        ]
        if fn == "cycle_count":
            n = sum(1 for _ in islice(nx.simple_cycles(g.subgraph(members)), MAX_ENUM + 1))
            return n if members and n <= MAX_ENUM else None
        if fn == "most_investing_listed":
            ms = set(members)
            scores = [(sum(1 for t in g.successors(m) if t in ms), m) for m in ms if m in listed]
            if not scores:
                return None
            best = max(scores, key=lambda s: (s[0], _neg(s[1])))
            return display(g, best[1]) if best[0] > 0 else None
    except (KeyError, TypeError, nx.NetworkXError):
        return None
    return None


def normalize_group(name: str, group_of: dict[str, str]) -> str | None:
    """'삼성 기업집단', '삼성그룹' 같은 표기를 집단 이름으로 맞춘다."""
    key = normalize(name).replace("기업집단", "").replace("그룹", "")
    for grp in set(group_of.values()):
        if normalize(grp) == key:
            return grp
    return None
