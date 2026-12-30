"""D(Text2Cypher)용 Kùzu 임베디드 그래프. 그래프 A를 그대로 적재한다.

Kùzu 는 프로세스 안에서 도는 그래프 DB 라 서버가 필요 없다(MIT). 2025-10 저장소가 보관(archived)
상태로 바뀌어 0.11.x 가 마지막 판이다.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import networkx as nx

_WRITE = re.compile(r"\b(CREATE|DELETE|SET|MERGE|DROP|COPY)\b", re.IGNORECASE)


def load_kuzu(g: nx.DiGraph, group_of: dict[str, str], listed: set[str], path: Path | None = None):
    import kuzu

    path = Path(path or tempfile.mkdtemp()) / "graph.kz"
    path.parent.mkdir(parents=True, exist_ok=True)
    db = kuzu.Database(str(path), buffer_pool_size=256 * 1024**2)
    conn = kuzu.Connection(db)
    conn.execute(
        "CREATE NODE TABLE Company(key STRING, name STRING, grp STRING, listed BOOLEAN, PRIMARY KEY(key))"
    )
    conn.execute("CREATE REL TABLE OWNS(FROM Company TO Company, ratio DOUBLE)")
    for key, data in g.nodes(data=True):
        conn.execute(
            "CREATE (:Company {key: $k, name: $n, grp: $g, listed: $l})",
            {"k": key, "n": data.get("name", key), "g": group_of.get(key, ""), "l": key in listed},
        )
    for a, b, r in g.edges(data="ratio"):
        conn.execute(
            "MATCH (a:Company {key: $a}), (b:Company {key: $b}) CREATE (a)-[:OWNS {ratio: $r}]->(b)",
            {"a": a, "b": b, "r": float(r)},
        )
    return db, conn


def run(conn, query: str, max_rows: int = 50) -> tuple[list[list] | None, str | None]:
    """(행 목록, 오류). 쓰기 질의는 막는다."""
    if _WRITE.search(query):
        return None, "읽기 질의만 허용"
    try:
        res = conn.execute(query)
        rows = []
        while res.has_next() and len(rows) < max_rows:
            rows.append(res.get_next())
        return rows, None
    except Exception as e:  # Kùzu 는 구문·바인딩 오류를 RuntimeError 로 올린다
        return None, str(e)[:500]
