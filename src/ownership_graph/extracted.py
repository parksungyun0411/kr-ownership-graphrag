"""B: LLM 추출 결과 → 그래프 B, 그리고 그래프 A 대비 엣지 정밀도·재현율.

그래프 B 를 만드는 규칙
- 지분율이 (0, 100] 범위의 숫자인 엣지만 쓴다.
- 양 끝이 사업보고서 '계열회사 현황(상세)' 표(규칙으로 읽음)에 있는 같은 집단 국내 계열회사인 엣지만 남긴다.
  B 는 텍스트에서 나온 정보만 쓴다. 표가 같은 보고서 안에 있으므로 공정위 목록은 쓰지 않는다.
- 같은 (출자회사, 피출자회사) 쌍이 여러 청크에서 나오면 가장 많이 나온 지분율을 쓴다(같으면 먼저 나온 값).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from ownership_graph.names import normalize


def load_extractions(out_dir: Path) -> list[dict]:
    rows = []
    for path in sorted(Path(out_dir).glob("extract_*.jsonl")):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return rows


def build_edges(extractions: list[dict], affiliates: dict[str, dict]) -> tuple[list[dict], dict]:
    """(그래프 B 엣지, 단계별 개수)."""
    stats = Counter()
    votes: dict[tuple[str, str], Counter] = {}
    names: dict[str, str] = {}
    for row in extractions:
        stats["chunks"] += 1
        edges = row.get("edges")
        if edges is None:
            stats["chunks_unparsed"] += 1
            continue
        for e in edges:
            stats["raw_edges"] += 1
            try:
                ratio = float(e["ratio"])
            except (KeyError, TypeError, ValueError):
                stats["bad_ratio"] += 1
                continue
            if not 0 < ratio <= 100:
                stats["bad_ratio"] += 1
                continue
            h, c = normalize(e.get("holder", "")), normalize(e.get("company", ""))
            ha, ca = affiliates.get(h), affiliates.get(c)
            if ha is None or ca is None or h == c:
                stats["not_affiliate_pair"] += 1
                continue
            if ha["group"] != ca["group"]:
                stats["cross_group"] += 1
                continue
            stats["kept_mentions"] += 1
            votes.setdefault((h, c), Counter())[round(ratio, 2)] += 1
            names.setdefault(h, ha["display"])
            names.setdefault(c, ca["display"])
    edges = []
    for (h, c), cnt in votes.items():
        ratio = cnt.most_common(1)[0][0]
        edges.append(
            {
                "holder": names[h],
                "company": names[c],
                "ratio": ratio,
                "group": affiliates[h]["group"],
            }
        )
    stats["edges"] = len(edges)
    return edges, dict(stats)


def edge_metrics(b_edges: list[dict], a_doc: dict, listed: set[str], tols=(0.1, 1.0)) -> dict:
    """그래프 A 대비 B 엣지 평가. 지분율은 맞춘 엣지 안에서 따로 본다."""
    a = {(normalize(e["holder"]), normalize(e["company"])): e["ratio"] for e in a_doc["edges"]}
    a_eval = {k: v for k, v in a.items() if k[0] in listed}
    b = {(normalize(e["holder"]), normalize(e["company"])): e["ratio"] for e in b_edges}
    hit_all = set(b) & set(a)
    hit_eval = set(b) & set(a_eval)
    b_eval = [k for k in b if k[0] in listed]
    reversed_ = {k for k in b if k not in a and (k[1], k[0]) in a}
    diffs = sorted(abs(b[k] - a[k]) for k in hit_all)
    out = {
        "b_edges": len(b),
        "a_edges": len(a),
        "a_edges_listed_holder": len(a_eval),
        "precision": len(hit_all) / len(b) if b else None,
        # A 가 상장사 출자만 담을 때(DART) 비상장사가 출자한 B 엣지는 맞고 틀림을 가릴 수 없어 따로 본다
        "b_edges_listed_holder": len(b_eval),
        "precision_listed_holder": len(hit_eval) / len(b_eval) if b_eval else None,
        "recall_listed_holder": len(hit_eval) / len(a_eval) if a_eval else None,
        "recall_all": len(hit_all) / len(a) if a else None,
        "reversed_direction": len(reversed_),
        "matched": len(hit_all),
        "ratio_median_abs_diff": diffs[len(diffs) // 2] if diffs else None,
    }
    for t in tols:
        ok = sum(1 for d in diffs if d <= t)
        out[f"ratio_within_{t}pp"] = ok / len(diffs) if diffs else None
        # 지분율까지 맞아야 맞은 것으로 치는 정밀도·재현율
        out[f"precision_ratio_{t}pp"] = ok / len(b) if b else None
        ok_eval = sum(1 for k in hit_eval if abs(b[k] - a[k]) <= t)
        out[f"recall_listed_holder_ratio_{t}pp"] = ok_eval / len(a_eval) if a_eval else None
    return out


def wrong_edges(b_edges: list[dict], truth: list[list[dict]], tol: float = 0.1) -> dict:
    """truth(그래프 A, DART 엣지) 어디에도 없는 B 엣지를 나눠 센다.

    - reversed: 방향만 거꾸로
    - other_company: 같은 출자회사가 다른 회사에 가진 실제 지분율과 같은 값. 행렬 표에서 열을 잘못 읽은 모양이다.
      우연히 겹치는 정도를 보려고, 출자회사를 같은 집단의 아무 출자회사로 바꿨을 때의 평균을 by_chance 에 둔다.
    - full: 지분율이 100% 라 other_company 인지 가릴 수 없는 것
    """
    stakes: dict[str, dict[str, set[float]]] = {}  # 집단 → 출자회사 → 실제 지분율
    pairs = set()
    for e in (e for edges in truth for e in edges):
        h, c = normalize(e["holder"]), normalize(e["company"])
        pairs.add((h, c))
        stakes.setdefault(e["group"], {}).setdefault(h, set()).add(e["ratio"])
    out = {"wrong": 0, "reversed": 0, "full": 0, "other_company": 0, "rest": 0, "by_chance": 0.0}
    for e in b_edges:
        h, c, group = normalize(e["holder"]), normalize(e["company"]), stakes.get(e["group"], {})
        if (h, c) in pairs:
            continue
        out["wrong"] += 1
        if (c, h) in pairs:
            out["reversed"] += 1
        elif e["ratio"] >= 100 - tol:
            out["full"] += 1
        else:
            same = {k: any(abs(e["ratio"] - r) <= tol for r in rs) for k, rs in group.items()}
            out["other_company" if same.get(h) else "rest"] += 1
            out["by_chance"] += sum(same.values()) / len(same) if same else 0.0
    return out
