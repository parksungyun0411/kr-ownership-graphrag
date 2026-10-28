"""수집 원본 → 엣지 목록. 출처는 둘이다.

- 공정위 주주현황(15091900): 계열회사마다 주주와 보통주 지분율. 그래프 A(정답)의 원천.
- DART 타법인 출자현황(otrCprInvstmntSttus): 상장사가 낸 사업보고서의 출자 내역. A와 대조할 때만 쓴다.

엣지는 {holder, company, ratio, group, source}. 이름은 ``names.display_name`` 으로 정리해 둔다.
자연인 주주는 엣지로 남기지 않고 집계 수만 센다(이름은 어디에도 쓰지 않는다).
"""

from __future__ import annotations

import json
from pathlib import Path

from ownership_graph.names import display_name, normalize

# 공정위 주주구분 중 회사(계열회사)로 보는 값. 활용신청 뒤 실제 값으로 확인해 채운다.
FTC_COMPANY_KINDS = {"계열회사"}


def to_float(text: str | None) -> float | None:
    if text is None:
        return None
    t = str(text).replace(",", "").replace("%", "").strip()
    if t in ("", "-"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def load_affiliates(raw_dir: Path) -> dict[str, dict]:
    """집단 대표회사 사업보고서의 '계열회사 현황(상세)' → {키: {display, group, listed, jurir}}."""
    out: dict[str, dict] = {}
    for path in sorted((Path(raw_dir) / "dart").glob("affiliates_*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        group = doc["summary"]["group"]
        for a in doc["affiliates"]:
            out[normalize(a["name"])] = {
                "display": display_name(a["name"]),
                "group": group,
                "listed": a["listed"],
                "jurir": a["jurir"],
            }
    return out


def dart_edges(raw_dir: Path, affiliates: dict[str, dict]) -> list[dict]:
    """상장사 → 같은 집단 국내 계열회사로 가는 출자 엣지(기말 지분율)."""
    raw = Path(raw_dir) / "dart"
    reports = json.loads((raw / "reports.json").read_text(encoding="utf-8"))
    edges = []
    for path in sorted((raw / "invest").glob("*.json")):
        rows = json.loads(path.read_text(encoding="utf-8")) or []
        code = path.stem
        holder_name = (reports.get(code) or {}).get("corp_name") or (
            rows[0]["corp_name"] if rows else ""
        )
        h = affiliates.get(normalize(holder_name))
        if h is None:
            continue
        for r in rows:
            c = affiliates.get(normalize(r["inv_prm"]))
            ratio = to_float(r.get("trmend_blce_qota_rt"))
            if c is None or c["group"] != h["group"] or not ratio:
                continue
            edges.append(
                {
                    "holder": h["display"],
                    "company": c["display"],
                    "ratio": ratio,
                    "group": h["group"],
                    "source": "dart",
                }
            )
    return edges


def ftc_edges(rows: list[dict], group: str, affiliates: dict[str, dict]) -> tuple[list[dict], dict]:
    """공정위 주주현황 행 → 회사 간 엣지, 그리고 주주구분별 행 수(자연인 포함, 이름 없음)."""
    edges, kinds = [], {}
    for r in rows:
        kind = r.get("shrholdrSe", "")
        kinds[kind] = kinds.get(kind, 0) + 1
        if kind not in FTC_COMPANY_KINDS:
            continue
        h = affiliates.get(normalize(r.get("shrholdrNm", "")))
        c = affiliates.get(normalize(r.get("entrprsNm", "")))
        ratio = to_float(r.get("nrmltyQotaRate"))
        if h is None or c is None or not ratio:
            continue
        edges.append(
            {
                "holder": h["display"],
                "company": c["display"],
                "ratio": ratio,
                "group": group,
                "source": "ftc",
            }
        )
    return edges, kinds
