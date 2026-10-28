"""사업보고서 평문 → 청크. B(LLM 추출)와 C(vanilla RAG)가 같은 청크를 쓴다.

- 블록 단위로 자른다. 블록은 빈 줄로 나뉜 문단 묶음 또는 표 하나다(``text.render`` 의 출력 형식).
- 블록을 ``max_chars`` 까지 이어 붙인다. 표 하나가 ``max_chars`` 를 넘으면 행 단위로 자르고,
  잘린 조각마다 표 머리 행을 다시 붙인다. 머리 행이 없으면 행렬 표의 열 이름(피출자회사)을 잃는다.
- 청크 앞에 ``[회사명 사업보고서 · 장 제목]`` 한 줄을 붙인다. 타법인출자 현황(상세)는 출자 주체가
  보고서 제출 회사라서, 이 줄이 없으면 누가 출자했는지 본문만으로 알 수 없다.
- '임원 겸직 현황' 소항목은 지운다. 지분과 무관하고 임원 개인 이름만 담고 있다.
- 본문이 글자 그대로 같은 청크는 하나만 남긴다. 같은 집단 상장사들이 집단 전체의 출자 행렬을
  각자 보고서에 싣기 때문에 중복이 많다.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

_NUMERIC = re.compile(r"^-?[\d,]+(\.\d+)?%?$")
_HEADING = re.compile(r"^(?:[가-하]\.|\d{1,2}[.)]|\(\d{1,2}\))\s?\S")
_OFFICER_TAIL = re.compile(r"(?:[가-하]\.|\d{1,2}[.)]|※)\s?[^.]{0,40}겸직\s*현황")
MAX_HEADER_ROWS = 4


def blocks(text: str) -> list[tuple[str, list[str]]]:
    """('table'|'text', 줄 목록) 목록."""
    out: list[tuple[str, list[str]]] = []
    for part in re.split(r"\n\s*\n", text.strip()):
        lines = [ln for ln in part.splitlines() if ln.strip()]
        if not lines:
            continue
        kind = "table" if sum(" | " in ln for ln in lines) >= max(1, len(lines) // 2) else "text"
        out.append((kind, lines))
    return out


def header_rows(lines: list[str]) -> list[str]:
    """숫자 칸이 처음 나오는 행 앞까지를 머리 행으로 본다(최대 4행)."""
    head = []
    for ln in lines[:MAX_HEADER_ROWS]:
        cells = [c.strip() for c in ln.split(" | ")]
        if any(_NUMERIC.match(c) for c in cells if c):
            break
        head.append(ln)
    return head if len(head) < len(lines) else lines[:1]


def split_table(lines: list[str], max_chars: int) -> list[list[str]]:
    head = header_rows(lines)
    body = lines[len(head) :]
    pieces, cur = [], list(head)
    size = sum(len(x) + 1 for x in cur)
    for ln in body:
        if size + len(ln) + 1 > max_chars and len(cur) > len(head):
            pieces.append(cur)
            cur, size = list(head), sum(len(x) + 1 for x in head)
        cur.append(ln)
        size += len(ln) + 1
    if len(cur) > len(head) or not pieces:
        pieces.append(cur)
    return pieces


def drop_officer_tables(text: str) -> str:
    """'임원 겸직' 이 든 소제목부터 다음 소제목 앞까지 지운다.

    소제목이 앞 문단 끝에 붙어 있는 경우('... 라. 회사와 계열회사간 임원 겸직 현황')는 그 앞까지만 남긴다.
    """
    out, skip = [], False
    for ln in text.splitlines():
        m = _OFFICER_TAIL.search(ln)
        if m:
            if ln[: m.start()].strip():
                out.append(ln[: m.start()].rstrip())
            skip = True
            continue
        if _HEADING.match(ln):
            skip = False
        if not skip:
            out.append(ln)
    return "\n".join(out)


def chunk_section(text: str, max_chars: int) -> list[str]:
    units: list[str] = []
    for kind, lines in blocks(drop_officer_tables(text)):
        joined = "\n".join(lines)
        if len(joined) <= max_chars:
            units.append(joined)
        elif kind == "table":
            units.extend("\n".join(p) for p in split_table(lines, max_chars))
        else:
            # 긴 문단은 줄 단위로 나눈다
            cur = ""
            for ln in lines:
                if cur and len(cur) + len(ln) + 1 > max_chars:
                    units.append(cur)
                    cur = ""
                cur = f"{cur}\n{ln}" if cur else ln
            if cur:
                units.append(cur)
    chunks, cur = [], ""
    for u in units:
        if cur and len(cur) + len(u) + 2 > max_chars:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n\n{u}" if cur else u
    if cur:
        chunks.append(cur)
    return chunks


def build_corpus(text_dir: Path, max_chars: int = 2000) -> tuple[list[dict], dict]:
    """data/text/*.json → (청크 목록, 통계). 청크: {chunk_id, group, corp_name, section, text}."""
    chunks: list[dict] = []
    seen: dict[str, str] = {}
    stats = {"docs": 0, "chunks_before_dedup": 0, "chars_before_dedup": 0}
    for path in sorted(Path(text_dir).glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        stats["docs"] += 1
        for section, text in doc["sections"].items():
            for body in chunk_section(text, max_chars):
                stats["chunks_before_dedup"] += 1
                stats["chars_before_dedup"] += len(body)
                digest = hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]
                if digest in seen:
                    continue
                seen[digest] = doc["corp_code"]
                head = f"[{doc['corp_name']} {doc['report_nm']} · {section}]"
                chunks.append(
                    {
                        "chunk_id": f"{doc['corp_code']}-{len(chunks):05d}",
                        "group": doc["group"],
                        "corp_name": doc["corp_name"],
                        "section": section,
                        "text": f"{head}\n{body}",
                    }
                )
    stats["chunks"] = len(chunks)
    stats["chars"] = sum(len(c["text"]) for c in chunks)
    return chunks, stats
