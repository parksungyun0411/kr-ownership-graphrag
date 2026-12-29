"""기업집단현황공시(대표회사용, 연 1회) 원본 XML → 소속회사, 계열회사 간 보통주 지분 엣지, 순환출자 고리.

공정거래법에 따라 기업집단 대표회사가 공정위에 내고 DART 에 실리는 공시다. '금년도 지정일 기준'(5월 1일)
표라 공정위 주주현황 API(15091900)와 기준일이 같고, 비상장 계열회사가 출자한 것까지 집단 전체가 들어 있다.
API 활용신청이 되어 있지 않아 그래프 A(정답)를 이 공시로 만든다.

읽는 표
- 1.(1) 회사개요: 소속회사 이름과 기업공개여부(상장)
- 3.(1) 소유지분현황: 회사마다 주주별 보통주 지분율. '계열회사' 행만 엣지로 만든다. 나머지 행에는 자연인
  이름이 있어 읽지 않는다.
- 3.(2) 국내 계열회사간 주식소유현황: 열이 출자회사, 행이 피출자회사인 행렬. 3.(1) 과 대조할 때만 쓴다.
  '보통주' 행의 지분율을 우선주까지 합친 주식 수로 나눠 적은 칸이 섞여 있어 엣지로는 쓰지 않는다.
- 4.(1) 국내 계열회사간 순환출자 현황: 집단이 직접 적은 고리. 그래프에서 센 고리와 대조한다.
"""

from __future__ import annotations

import re

from ownership_graph.names import normalize
from ownership_graph.sources import to_float
from ownership_graph.text import _clean

_TITLE_RE = re.compile(r"<TITLE\b[^>]*>(.*?)</TITLE>", re.S)
_TABLE_RE = re.compile(r"<TABLE\b.*?</TABLE>", re.S)
_ROW_RE = re.compile(r"<TR\b[^>]*>(.*?)</TR>", re.S)
_CELL_RE = re.compile(r"<(TH|TD|TE|TU)\b([^>]*)>(.*?)</\1>", re.S)
_SPAN_RE = re.compile(r'(COL|ROW)SPAN="(\d+)"')
# '인사이트홀딩스(주) 주1)' 같은 각주 표시
_FOOTNOTE_RE = re.compile(r"\s*주\s*\d+\)\s*$")


def grid(table_xml: str) -> list[list[str]]:
    """표를 rowspan·colspan 을 펼친 칸 배열로."""
    rows: list[list[str]] = []
    carry: dict[int, tuple[str, int]] = {}  # 열 → (위 행에서 내려온 값, 남은 행 수)
    for row_xml in _ROW_RE.findall(table_xml):
        row = {c: v for c, (v, _) in carry.items()}
        carry = {c: (v, n - 1) for c, (v, n) in carry.items() if n > 1}
        col = 0
        for _, attrs, body in _CELL_RE.findall(row_xml):
            span = {k: int(n) for k, n in _SPAN_RE.findall(attrs)}
            while col in row:
                col += 1
            for c in range(col, col + span.get("COL", 1)):
                row[c] = _clean(body)
                if span.get("ROW", 1) > 1:
                    carry[c] = (row[c], span["ROW"] - 1)
            col += span.get("COL", 1)
        rows.append([row.get(c, "") for c in range(max(row, default=-1) + 1)])
    return rows


def _tables(xml: str, title: str) -> list[list[list[str]]]:
    """제목에 title 이 든 절의 표들(다음 제목 전까지)."""
    titles = list(_TITLE_RE.finditer(xml))
    for m, nxt in zip(titles, [*titles[1:], None], strict=True):
        if title in _clean(m.group(1)):
            return [grid(t) for t in _TABLE_RE.findall(xml[m.end() : nxt.start() if nxt else None])]
    raise ValueError(f"'{title}' 절이 없음")


def company(cell: str) -> str:
    return _FOOTNOTE_RE.sub("", cell)


def companies(xml: str) -> list[dict]:
    """소속회사 {name, listed}. 표의 '합계' 행에 적힌 회사 수와 다르면 오류."""
    for rows in _tables(xml, "(1) 회사개요"):
        if not rows or "기업공개여부" not in rows[0]:
            continue
        ipo = rows[0].index("기업공개여부")
        out = [
            {"name": company(r[1]), "listed": r[ipo] == "상장"} for r in rows[1:] if r[0] != "합계"
        ]
        total = next((re.search(r"\d+", r[1]) for r in rows if r[0] == "합계"), None)
        if total and int(total.group()) != len(out):
            raise ValueError(f"소속회사 {len(out)}곳을 읽었는데 합계 행은 {total.group()}곳")
        return out
    raise ValueError("회사개요 표가 없음")


def shareholder_edges(xml: str) -> list[dict]:
    """3.(1) 소유지분현황의 계열회사 주주 → {holder, company, ratio(보통주 %)}. 국외 계열회사도 섞여 있다."""
    out = []
    for rows in _tables(xml, "소유지분현황"):
        for r in rows:
            if len(r) == 12 and r[3].startswith("계열회사") and (ratio := to_float(r[7])):
                out.append({"holder": company(r[5]), "company": company(r[1]), "ratio": ratio})
    return out


def matrix_edges(xml: str) -> list[dict]:
    """3.(2) 행렬의 '보통주' 행 → {holder, company, ratio}. '소계'·'합계' 열과 행도 그대로 나온다."""
    out = []
    for rows in _tables(xml, "계열회사간 주식소유현황"):
        head = next((i for i, r in enumerate(rows) if "지분율" in r), 0)
        for r in rows[head + 1 :] if head else []:
            for c, cell in enumerate(r):
                if r[3] == "보통주" and rows[head][c] == "지분율" and (ratio := to_float(cell)):
                    holder = company(rows[head - 1][c])
                    out.append({"holder": holder, "company": company(r[2]), "ratio": ratio})
    return out


def reported_cycles(xml: str) -> list[tuple[str, ...]]:
    """4.(1) 순환출자 현황의 고리. ``answers.cycles`` 와 같은 꼴(정규화 이름, 가장 작은 키부터)."""
    out = set()
    for rows in _tables(xml, "계열회사간 순환출자 현황"):
        for r in rows:
            if not r or not r[0].isdigit() or "→" not in r:
                continue
            names = [normalize(c.lstrip("★●☆○ ")) for c in r[1:] if c not in ("→", "-", "")]
            i = names.index(min(names[:-1]))
            out.add(tuple(names[i:-1] + names[:i]))
    return sorted(out, key=lambda c: (len(c), c))
