"""질문 60문항과 정답 생성. 정답은 그래프 A 계산(``answers``)으로만 만든다.

유형별 문항 수(계획서 기준): 단일 홉 20, 다중 홉 25, 집계 15.

문항을 고르는 조건
- 정답 계산에 쓰이는 엣지의 출자 주체가 모두 상장 계열사여야 한다. 상장사는 사업보고서
  '타법인출자 현황(상세)'에 자기 출자 내역을 싣기 때문에, 이 조건이면 텍스트 방식(B·C)도 원리상
  정답 근거를 본문에서 찾을 수 있다.
- 동점이나 반올림으로 답이 갈리는 문항은 뺀다(최대주주 비교는 1·2위 차이 0.5%p 이상).
- 수치 문항은 정답이 0.5% 이상인 것만 쓴다.
- 질문에 나오는 회사는 사업보고서 계열회사 목록에도 있는 이름이어야 한다(``askable``).
- 라우터와 프롬프트를 고칠 때 본 개발용 질문(``used``)은 다른 후보가 모자랄 때만 다시 쓴다.

질문 문장은 여기서 템플릿으로 만들고, 자연스러운 문장으로 바꾸는 일만 LLM에 맡긴다(``phrase``).
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable

import networkx as nx

from ownership_graph import answers as A
from ownership_graph.names import normalize

TOLERANCE_ABS = 0.3
TOLERANCE_REL = 0.02

PLAN = {
    "direct_stake": ("single", 12),
    "largest_holder": ("single", 8),
    "effective_stake": ("multi", 10),
    "stake_via": ("multi", 6),
    "path_count": ("multi", 4),
    "top_of_chain": ("multi", 5),
    "total_affiliate_stake": ("aggregate", 5),
    "holdings_count": ("aggregate", 4),
    "cycle_count": ("aggregate", 3),
    "most_investing_listed": ("aggregate", 3),
}

TEMPLATES = {
    "direct_stake": "{holder}은(는) {company} 지분을 보통주 기준 몇 % 보유하고 있습니까?",
    "largest_holder": "{company}의 지분을 가장 많이 보유한 계열회사는 어디입니까?",
    "effective_stake": (
        "{holder}이(가) 직접 보유분과 다른 계열회사를 거친 간접 보유분을 모두 합쳐 {company}에 대해 갖는 "
        "실효 지분율은 몇 %입니까? (출자 경로마다 지분율을 곱하고 경로들을 더한 값)"
    ),
    "stake_via": (
        "{holder}이(가) {middle}을(를) 거쳐 {company}에 대해 갖는 간접 지분율은 몇 %입니까? "
        "({holder}의 {middle} 지분율과 {middle}의 {company} 지분율의 곱)"
    ),
    "path_count": "{holder}에서 {company}까지 계열회사 간 출자로 이어지는 경로는 모두 몇 개입니까?",
    "top_of_chain": (
        "{company}의 지분을 가장 많이 가진 계열회사를 찾고, 다시 그 회사의 지분을 가장 많이 가진 "
        "계열회사를 찾는 식으로 계속 올라가면 마지막에 닿는 회사는 어디입니까?"
    ),
    "total_affiliate_stake": "계열회사들이 보유한 {company} 지분율을 모두 더하면 몇 %입니까?",
    "holdings_count": "{holder}이(가) 직접 지분을 보유한 같은 기업집단 계열회사는 몇 곳입니까?",
    "cycle_count": (
        "{group} 기업집단 안에서 계열회사 간 출자가 고리처럼 이어지는 순환출자 고리는 몇 개입니까? "
        "(서로 지분을 가진 두 회사도 고리 하나로 셉니다)"
    ),
    "most_investing_listed": (
        "{group} 기업집단 상장 계열회사 중 가장 많은 계열회사에 직접 출자한 회사는 어디입니까?"
    ),
}

ANSWER_TYPE = {
    "direct_stake": "number",
    "largest_holder": "entity",
    "effective_stake": "number",
    "stake_via": "number",
    "path_count": "count",
    "top_of_chain": "entity",
    "total_affiliate_stake": "number",
    "holdings_count": "count",
    "cycle_count": "count",
    "most_investing_listed": "entity",
}


_JOSA = re.compile(r"(\S)(은\(는\)|이\(가\)|을\(를\)|과\(와\))")


def fix_josa(text: str) -> str:
    """'삼성전자은(는)' → '삼성전자는'. 마지막 글자가 한글이 아니면 받침 없는 쪽으로 둔다."""

    def pick(m: re.Match) -> str:
        ch, pair = m.group(1), m.group(2)
        batchim = "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 != 0
        return ch + (pair[0] if batchim else pair[2])

    return _JOSA.sub(pick, text)


def question_key(q: dict) -> tuple[str, ...]:
    """같은 질문인지 가리는 키: 유형과 정규화한 인자."""
    args = [x for v in q["call"]["args"].values() for x in (v if isinstance(v, list) else [v])]
    return (q["kind"], *(normalize(x) for x in args))


class QuestionBuilder:
    def __init__(
        self,
        g: nx.DiGraph,
        listed: Iterable[str],
        groups: dict[str, str],
        seed: int = 42,
        askable: set[str] | None = None,
        used: list[dict] | None = None,
    ):
        """g: 그래프 A(키는 정규화 이름), listed: 상장 계열사 키, groups: 키 → 집단 이름.
        askable: 질문에 써도 되는 회사 키(없으면 모두), used: 되도록 다시 내지 않을 질문."""
        self.g = g
        self.listed = set(listed) & set(g.nodes)
        self.groups = groups
        self.rng = random.Random(seed)
        self.askable = askable if askable is not None else set(g.nodes)
        self.used = {question_key(q) for q in used or []}

    # 근거 엣지가 모두 상장사 출자인지
    def _listed_edges(self, edges: Iterable[tuple[str, str]]) -> bool:
        return all(h in self.listed for h, _ in edges)

    def _in_complete(self, c: str) -> bool:
        return self._listed_edges((h, c) for h in self.g.predecessors(c))

    def _name(self, key: str) -> str:
        return A.display(self.g, key)

    def _pick(self, kind: str, cands: list[tuple], n_names: int) -> list[tuple]:
        """cands: (집단, 질문에 나오는 회사 키 n_names 개, 나머지...)."""
        cands = sorted(cands, key=repr)
        self.rng.shuffle(cands)
        fresh, seen = [], []
        for c in cands:
            names = c[1 : 1 + n_names]
            if self.askable.issuperset(names):
                key = (kind, *(names or (normalize(c[0]),)))
                (seen if key in self.used else fresh).append(c)
        out, n = [], PLAN[kind][1]
        for pool in (fresh, seen):
            # 같은 집단이 몰리지 않게 집단을 돌아가며 고른다
            by_group: dict[str, list] = {}
            for c in pool:
                by_group.setdefault(c[0], []).append(c)
            while len(out) < n and any(by_group.values()):
                for grp in sorted(by_group):
                    if by_group[grp] and len(out) < n:
                        out.append(by_group[grp].pop())
        return out

    def _q(self, kind: str, group: str, fields: dict, call_args: dict, gold, evidence) -> dict:
        names = {k: self._name(v) if k != "group" else v for k, v in fields.items()}
        return {
            "kind": kind,
            "type": PLAN[kind][0],
            "group": group,
            "answer_type": ANSWER_TYPE[kind],
            "template_question": fix_josa(TEMPLATES[kind].format(**names)),
            "entities": [v for k, v in names.items() if k != "group"],
            "call": {"function": kind, "args": call_args},
            "gold": gold,
            "evidence": evidence,
        }

    def _gold_entity(self, key: str | None) -> str | None:
        return None if key is None else self._name(key)

    def build(self) -> list[dict]:
        g, qs = self.g, []
        grp = self.groups

        edges = [
            (grp[h], h, c) for h, c, r in g.edges(data="ratio") if h in self.listed and r >= 0.5
        ]
        for gname, h, c in self._pick("direct_stake", edges, 2):
            qs.append(
                self._q(
                    "direct_stake", gname, {"holder": h, "company": c},
                    {"holder": self._name(h), "company": self._name(c)},
                    round(g[h][c]["ratio"], 4), [[h, c]],
                )
            )  # fmt: skip

        largest = []
        for c in g.nodes:
            ins = sorted((r for _, _, r in g.in_edges(c, data="ratio")), reverse=True)
            if len(ins) >= 2 and ins[0] - ins[1] >= 0.5 and self._in_complete(c):
                largest.append((grp[c], c))
        for gname, c in self._pick("largest_holder", largest, 1):
            top = A.largest_holder(g, self._name(c))
            qs.append(
                self._q(
                    "largest_holder", gname, {"company": c}, {"company": self._name(c)},
                    self._gold_entity(top), [[h, c] for h in g.predecessors(c)],
                )
            )  # fmt: skip

        eff, via, cnt = [], [], []
        for h in sorted(self.listed):
            for c in nx.descendants(g, h):
                paths = A.ownership_paths(g, self._name(h), self._name(c))
                if not paths or not all(
                    self._listed_edges(zip(p, p[1:], strict=False)) for p in paths
                ):
                    continue
                if any(len(p) > 2 for p in paths):
                    val = sum(A.path_product(g, p) for p in paths)
                    if val >= 0.5:
                        eff.append((grp[h], h, c, val, paths))
                    if 2 <= len(paths) <= 6:
                        cnt.append((grp[h], h, c, len(paths), paths))
                for p in paths:
                    if len(p) == 3 and A.path_product(g, p) >= 0.5:
                        via.append((grp[h], p[0], p[1], p[2]))
        for gname, h, c, val, paths in self._pick("effective_stake", eff, 2):
            qs.append(
                self._q(
                    "effective_stake", gname, {"holder": h, "company": c},
                    {"holder": self._name(h), "company": self._name(c)}, round(val, 4), paths,
                )
            )  # fmt: skip
        for gname, a, b, c in self._pick("stake_via", via, 3):
            val = A.path_product(g, [a, b, c])
            qs.append(
                self._q(
                    "stake_via", gname, {"holder": a, "middle": b, "company": c},
                    {"path": [self._name(a), self._name(b), self._name(c)]}, round(val, 4),
                    [[a, b, c]],
                )
            )  # fmt: skip
        for gname, h, c, n, paths in self._pick("path_count", cnt, 2):
            qs.append(
                self._q(
                    "path_count", gname, {"holder": h, "company": c},
                    {"holder": self._name(h), "company": self._name(c)}, n, paths,
                )
            )  # fmt: skip

        chains = []
        for c in g.nodes:
            seen, cur, ok = [c], c, True
            while True:
                if not self._in_complete(cur):
                    ok = False
                    break
                up = A.largest_holder(g, self._name(cur))
                if up is None or up in seen:
                    break
                ins = sorted((r for _, _, r in g.in_edges(cur, data="ratio")), reverse=True)
                if len(ins) >= 2 and ins[0] - ins[1] < 0.5:
                    ok = False
                    break
                seen.append(up)
                cur = up
            if ok and len(seen) >= 3:
                chains.append((grp[c], c, seen))
        for gname, c, seen in self._pick("top_of_chain", chains, 1):
            qs.append(
                self._q(
                    "top_of_chain", gname, {"company": c}, {"company": self._name(c)},
                    self._name(seen[-1]), [seen],
                )
            )  # fmt: skip

        totals = [(grp[c], c) for c in g.nodes if g.in_degree(c) >= 2 and self._in_complete(c)]
        for gname, c in self._pick("total_affiliate_stake", totals, 1):
            qs.append(
                self._q(
                    "total_affiliate_stake", gname, {"company": c}, {"company": self._name(c)},
                    round(A.total_affiliate_stake(g, self._name(c)), 4),
                    [[h, c] for h in g.predecessors(c)],
                )
            )  # fmt: skip

        holders = [(grp[h], h) for h in self.listed if g.out_degree(h) >= 2]
        for gname, h in self._pick("holdings_count", holders, 1):
            qs.append(
                self._q(
                    "holdings_count", gname, {"holder": h}, {"holder": self._name(h)},
                    g.out_degree(h), [[h, c] for c in g.successors(h)],
                )
            )  # fmt: skip

        group_names = sorted(set(grp[n] for n in g.nodes))
        cyc_groups = []
        for gname in group_names:
            members = [n for n in g.nodes if grp[n] == gname]
            cyc = A.cycles(g, members)
            cyc_edges = {(a, b) for cy in cyc for a, b in zip(cy, cy[1:] + cy[:1], strict=False)}
            if self._listed_edges(cyc_edges):
                cyc_groups.append((gname, len(cyc), cyc))
        # 고리가 있는 집단을 먼저 고르고, 모자라면 고리가 없는 집단으로 채운다. 고리가 있는 집단은 하나뿐이라
        # 개발용 질문에 나왔어도 뺄 수 없다
        cyc_groups.sort(
            key=lambda x: (
                x[1] == 0,
                ("cycle_count", normalize(x[0])) in self.used,
                self.rng.random(),
            )
        )
        for gname, n, cyc in cyc_groups[: PLAN["cycle_count"][1]]:
            qs.append(
                self._q(
                    "cycle_count", gname, {"group": gname}, {"group": gname}, n,
                    [list(c) for c in cyc],
                )
            )  # fmt: skip

        most = []
        for gname in group_names:
            members = [n for n in g.nodes if grp[n] == gname]
            listed = [m for m in members if m in self.listed]
            ms = set(members)
            scores = sorted(
                ((sum(1 for t in g.successors(m) if t in ms), m) for m in listed), reverse=True
            )
            if len(scores) >= 2 and scores[0][0] > scores[1][0]:
                most.append((gname, scores[0][1], scores[0][0]))
        for gname, top, n in self._pick("most_investing_listed", most, 0):
            qs.append(
                self._q(
                    "most_investing_listed", gname, {"group": gname}, {"group": gname},
                    self._name(top), [[top, f"out_degree={n}"]],
                )
            )  # fmt: skip

        for i, q in enumerate(qs, 1):
            q["qid"] = f"q{i:02d}"
        return qs


def counts(qs: list[dict]) -> dict:
    out: dict[str, int] = {}
    for q in qs:
        out[q["kind"]] = out.get(q["kind"], 0) + 1
    return out
