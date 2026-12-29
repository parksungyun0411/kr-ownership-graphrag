"""로컬 단계: 그래프 A, 출처 대조, 청크, 질문, Kaggle 입력 묶음.

그래프 A 의 출처(source)
- disclosure: 기업집단현황공시(대표회사용). 최종 비교에 쓴다.
- ftc: 공정위 API 3종. 활용신청이 되어 있어야 받을 수 있다.
- dart: 타법인 출자현황. 정답과 본문이 같은 사업보고서에서 나오므로 개발용 점검에만 쓴다.

산출물
- data/processed/ (커밋 제외): corpus.jsonl, ftc_kinds.json, dev/(개발용 질문과 DART 그래프)
- results/ (커밋): graph_a.json, questions.json, crosscheck.json, disclosure_check.json, corpus_stats.json, graph_stats.json
"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

from ownership_graph import answers as A
from ownership_graph import disclosure as D
from ownership_graph.config import Settings
from ownership_graph.corpus import build_corpus
from ownership_graph.ftc import FtcClient
from ownership_graph.names import display_name, normalize
from ownership_graph.questions import QuestionBuilder, counts
from ownership_graph.sources import dart_edges, ftc_edges, load_affiliates

RESULTS = Path("results")


def _write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 공정위 수집
def collect_ftc(s: Settings, client: FtcClient, group_names: list[str]) -> dict:
    """지정 집단 목록 → 대상 집단의 소속회사·주주현황. 받은 파일은 다시 받지 않는다."""
    root = s.raw_dir / "ftc" / s.present_ym
    root.mkdir(parents=True, exist_ok=True)
    gpath = root / "groups.json"
    if not gpath.exists():
        _write(gpath, client.groups(s.present_ym))
    groups = _read(gpath)
    by_name = {normalize(g["unityGrupNm"]): g for g in groups}
    summary = {}
    for name in group_names:
        g = by_name.get(normalize(name))
        if g is None:
            summary[name] = "지정 목록에 없음"
            continue
        code = g["unityGrupCode"]
        for op, fn in (("affiliates", client.affiliates), ("stockholders", client.stockholders)):
            path = root / f"{op}_{code}.json"
            if not path.exists():
                _write(path, fn(s.present_ym, code))
        summary[name] = {
            "code": code,
            "affiliates": len(_read(root / f"affiliates_{code}.json")),
            "stockholder_rows": len(_read(root / f"stockholders_{code}.json")),
        }
    return summary


def ftc_affiliates(
    s: Settings, group_names: list[str], dart_aff: dict[str, dict]
) -> dict[str, dict]:
    """공정위 소속회사 목록. 상장 여부는 사업보고서 '계열회사 현황(상세)'를 법인등록번호 끝 10자리로 잇는다."""
    root = s.raw_dir / "ftc" / s.present_ym
    groups = {normalize(g["unityGrupNm"]): g for g in _read(root / "groups.json")}
    by_jurir = {v["jurir"][-10:]: v for v in dart_aff.values()}
    out = {}
    for name in group_names:
        g = groups.get(normalize(name))
        if g is None:
            continue
        for a in _read(root / f"affiliates_{g['unityGrupCode']}.json"):
            jur = (a.get("jurirno") or "").replace("-", "")
            d = by_jurir.get(jur[-10:]) or dart_aff.get(normalize(a["entrprsNm"]))
            out[normalize(a["entrprsNm"])] = {
                "display": display_name(a["entrprsNm"]),
                "group": name,
                "listed": bool(d and d["listed"]),
                "jurir": jur,
                "code": g["unityGrupCode"],
            }
    return out


# ---------------------------------------------------------------- 그래프 A
def load_disclosures(s: Settings, group_names: list[str]) -> dict[str, str]:
    """집단 → 기업집단현황공시 원본 XML."""
    root = s.raw_dir / "dart"
    index = _read(root / "disclosures.json")
    return {
        name: gzip.decompress(
            (root / "docs" / f"{index[name]['rcept_no']}.xml.gz").read_bytes()
        ).decode("utf-8", errors="replace")
        for name in group_names
    }


def disclosure_graph(
    xmls: dict[str, str], dart_aff: dict[str, dict]
) -> tuple[dict[str, dict], list[dict]]:
    """(소속회사, 엣지). 사업보고서에도 있는 회사는 사업보고서 표기를 이름으로 쓴다."""
    aff, edges = {}, []
    for name, xml in xmls.items():
        for c in D.companies(xml):
            k = normalize(c["name"])
            aff[k] = {
                "display": dart_aff[k]["display"] if k in dart_aff else display_name(c["name"]),
                "group": name,
                "listed": c["listed"],
            }
        for e in D.shareholder_edges(xml):
            h, c = aff.get(normalize(e["holder"])), aff.get(normalize(e["company"]))
            if h is None or c is None:  # 국외 계열회사
                continue
            edges.append(
                {
                    "holder": h["display"],
                    "company": c["display"],
                    "ratio": e["ratio"],
                    "group": name,
                    "source": "disclosure",
                }
            )
    return aff, edges


def disclosure_check(xmls: dict[str, str], doc: dict, tol: float = 0.1) -> dict:
    """그래프 A 를 같은 공시의 다른 표 둘과 대조한다: 계열회사간 주식소유현황 행렬, 순환출자 현황."""
    g, group_of, _ = load_graph(doc)
    out = {}
    for name, xml in xmls.items():
        members = [n for n in g if group_of.get(n) == name]
        ms = set(members)
        a = {(h, c): r for h, c, r in g.edges(data="ratio") if h in ms}
        m = {}
        for e in D.matrix_edges(xml):
            h, c = normalize(e["holder"]), normalize(e["company"])
            if h in ms and c in ms and h != c:
                m[h, c] = e["ratio"]
        both = set(a) & set(m)
        mine, theirs = A.cycles(g, members), D.reported_cycles(xml)
        out[name] = {
            "edges": len(a),
            "matrix_edges": len(m),
            "same_ratio": sum(1 for k in both if abs(a[k] - m[k]) <= tol),
            "ratio_diff": [[*k, a[k], m[k]] for k in sorted(both) if abs(a[k] - m[k]) > tol],
            "only_shareholder_table": [[*k, a[k]] for k in sorted(set(a) - set(m))],
            "only_matrix": [[*k, m[k]] for k in sorted(set(m) - set(a))],
            "cycles": len(mine),
            "cycles_reported": len(theirs),
            "cycles_same": mine == theirs,
        }
    return out


def build_graph_a(s: Settings, group_names: list[str], source: str = "disclosure") -> dict:
    """그래프 A: 회사 노드, 계열회사 간 보통주 지분 엣지. source 는 모듈 설명 참고."""
    dart_aff = load_affiliates(s.raw_dir)
    if source == "ftc":
        aff = ftc_affiliates(s, group_names, dart_aff)
        root = s.raw_dir / "ftc" / s.present_ym
        edges, kinds = [], {}
        for name in group_names:
            code = next((v["code"] for v in aff.values() if v["group"] == name), None)
            if code is None:
                continue
            e, k = ftc_edges(_read(root / f"stockholders_{code}.json"), name, aff)
            edges += e
            kinds[name] = k
        _write(s.processed_dir / "ftc_kinds.json", kinds)
    elif source == "disclosure":
        aff, edges = disclosure_graph(load_disclosures(s, group_names), dart_aff)
    else:
        aff, edges = dart_aff, dart_edges(s.raw_dir, dart_aff)
    nodes = [
        {
            "name": v["display"],
            "group": v["group"],
            "listed": v["listed"],
            # 사업보고서 계열회사 목록에 없는 이름(그 뒤 편입·개명)은 텍스트 방식이 알 수 없다
            "in_reports": k in dart_aff,
        }
        for k, v in aff.items()
    ]
    return {"source": source, "present_ym": s.present_ym, "nodes": nodes, "edges": edges}


def load_graph(doc: dict):
    g = A.build_graph(doc["edges"])
    for n in doc["nodes"]:
        k = normalize(n["name"])
        if k not in g:
            g.add_node(k, name=n["name"], group=n["group"])
    group_of = {normalize(n["name"]): n["group"] for n in doc["nodes"]}
    listed = {normalize(n["name"]) for n in doc["nodes"] if n["listed"]}
    return g, group_of, listed


def graph_stats(doc: dict) -> dict:
    g, group_of, listed = load_graph(doc)
    out = {"source": doc["source"], "present_ym": doc.get("present_ym"), "groups": {}}
    for grp in sorted(set(group_of.values())):
        members = [n for n in g if group_of.get(n) == grp]
        sub_edges = [(a, b) for a, b in g.edges if group_of.get(a) == grp]
        out["groups"][grp] = {
            "companies": len(members),
            "listed": sum(1 for m in members if m in listed),
            "edges": len(sub_edges),
            "edges_from_listed": sum(1 for a, _ in sub_edges if a in listed),
            "cycles": len(A.cycles(g, members)),
        }
    out["total_edges"] = g.number_of_edges()
    out["total_companies"] = g.number_of_nodes()
    return out


# ---------------------------------------------------------------- 교차 검증
def crosscheck(s: Settings, doc: dict, tol: float = 0.1) -> dict:
    """그래프 A 엣지와 DART 타법인 출자현황 엣지를 같은 (출자회사, 피출자회사) 쌍으로 맞춘다.

    DART 쪽은 상장사가 낸 사업보고서만 있으므로 비교 범위는 출자회사가 상장사인 엣지다.
    지분율 차이가 tol(%p)을 넘으면 불일치로 센다.
    """
    g, group_of, listed = load_graph(doc)
    in_a = {(h, c): r for h, c, r in g.edges(data="ratio") if h in listed}
    dart: dict[tuple[str, str], float] = {}
    for e in dart_edges(s.raw_dir, load_affiliates(s.raw_dir)):
        key = (normalize(e["holder"]), normalize(e["company"]))
        dart[key] = dart.get(key, 0.0) + e["ratio"]
    rows = []
    for key in sorted(set(in_a) | set(dart)):
        a, b = in_a.get(key), dart.get(key)
        status = (
            "a_only" if b is None else "dart_only" if a is None
            else "match" if abs(a - b) <= tol else "ratio_diff"
        )  # fmt: skip
        rows.append(
            {
                "holder": key[0],
                "company": key[1],
                "group": group_of.get(key[0]),
                "a": a,
                "dart": b,
                "status": status,
            }
        )
    summary: dict[str, int] = {}
    for r in rows:
        summary[r["status"]] = summary.get(r["status"], 0) + 1
    return {"tolerance_pp": tol, "summary": summary, "rows": rows}


# ---------------------------------------------------------------- 청크·질문·Kaggle 입력
def make_corpus(s: Settings, max_chars: int = 2000) -> dict:
    chunks, stats = build_corpus(s.text_dir, max_chars)
    path = s.processed_dir / "corpus.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    stats["max_chars"] = max_chars
    _write(RESULTS / "corpus_stats.json", stats)
    return stats


def build_questions(doc: dict, seed: int = 42, used: list[dict] | None = None) -> list[dict]:
    """used: 이미 쓴 개발용 질문. 다른 후보가 있으면 같은 질문을 다시 내지 않는다."""
    g, group_of, listed = load_graph(doc)
    askable = {normalize(n["name"]) for n in doc["nodes"] if n.get("in_reports", True)}
    return QuestionBuilder(g, listed, group_of, seed=seed, askable=askable, used=used).build()


def kaggle_inputs(s: Settings, dest: Path) -> list[str]:
    """Kaggle 비공개 데이터셋으로 올릴 폴더. 코드, 청크, 최종 질문과 그래프 A, dev/ 에 개발용 질문과 DART 그래프."""
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "src").mkdir(parents=True)
    shutil.copytree(
        Path(__file__).parent,
        dest / "src" / "ownership_graph",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy(Path("kaggle") / "requirements-gpu.txt", dest / "requirements-gpu.txt")
    shutil.copy(s.processed_dir / "corpus.jsonl", dest / "corpus.jsonl")
    shutil.copy(RESULTS / "questions.json", dest / "questions.json")
    shutil.copy(RESULTS / "graph_a.json", dest / "graph_a.json")
    shutil.copytree(s.processed_dir / "dev", dest / "dev")
    return sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())


def question_counts(qs: list[dict]) -> dict:
    return counts(qs)
