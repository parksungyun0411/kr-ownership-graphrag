"""사업보고서 원본 XML(DART document.xml)에서 계열회사 관련 장을 골라 평문으로 바꾼다.

B(LLM 추출 그래프)와 C(vanilla RAG)는 이 평문만 입력으로 쓴다. 표는 행 하나를 한 줄로,
칸은 `` | `` 로 이어 붙인다. 빈 칸도 자리를 남겨 행렬 표(계열회사간 출자현황)의 열 위치가
유지되게 한다. rowspan·colspan 은 펼치지 않는다.

DART 원본 XML 은 ``<SECTION-1>``·``<SECTION-2>`` 안에 ``<TITLE>`` 이 있고, 본문은 ``<P>``,
``<TABLE><THEAD|TBODY><TR><TH|TD|TE|TU>`` 로 되어 있다. 잘 짜인 XML 이 아닐 때가 있어(이스케이프되지
않은 ``&`` 등) 파서 대신 정규식으로 읽는다.
"""

from __future__ import annotations

import html
import re

# 사업보고서에서 쓰는 장. 제목 앞부분으로 찾는다.
TARGET_SECTIONS = (
    "IX. 계열회사 등에 관한 사항",
    "2. 계열회사 현황(상세)",
    "3. 타법인출자 현황(상세)",
)

_SECTION_RE = re.compile(r"<SECTION-(\d)[^>]*>\s*<TITLE[^>]*>(.*?)</TITLE>", re.S)
_BLOCK_RE = re.compile(r"<TABLE\b.*?</TABLE>|<P\b[^>]*>.*?</P>|<TITLE\b[^>]*>.*?</TITLE>", re.S)
_ROW_RE = re.compile(r"<TR\b[^>]*>(.*?)</TR>", re.S)
_CELL_RE = re.compile(r"<(TH|TD|TE|TU)\b[^>]*>(.*?)</\1>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _clean(fragment: str) -> str:
    text = _TAG_RE.sub(" ", fragment)
    text = html.unescape(text).replace("　", " ")
    return _WS_RE.sub(" ", text).strip()


def find_sections(xml: str, titles: tuple[str, ...] = TARGET_SECTIONS) -> dict[str, str]:
    """제목이 ``titles`` 중 하나로 시작하는 장의 원본 XML 조각. 같은 제목은 처음 것만."""
    found: dict[str, str] = {}
    for m in _SECTION_RE.finditer(xml):
        level, title = m.group(1), _clean(m.group(2))
        key = next((t for t in titles if title.startswith(t)), None)
        if key is None or key in found:
            continue
        end = xml.find(f"</SECTION-{level}>", m.end())
        found[key] = xml[m.start() : end if end != -1 else len(xml)]
    return found


def render_table(table_xml: str) -> list[str]:
    lines = []
    for row in _ROW_RE.findall(table_xml):
        cells = [_clean(c) for _, c in _CELL_RE.findall(row)]
        if any(cells):
            lines.append(" | ".join(cells))
    return lines


def render(section_xml: str) -> str:
    """장 하나를 평문으로. 표는 앞뒤에 빈 줄을 둬 청크 분할기가 표 경계를 알 수 있게 한다."""
    out: list[str] = []
    for m in _BLOCK_RE.finditer(section_xml):
        block = m.group(0)
        if block.startswith("<TABLE"):
            rows = render_table(block)
            if rows:
                out.append("")
                out.extend(rows)
                out.append("")
        else:
            text = _clean(block)
            if text:
                out.append(text)
    text = "\n".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def report_text(xml: str, titles: tuple[str, ...] = TARGET_SECTIONS) -> dict[str, str]:
    return {title: render(frag) for title, frag in find_sections(xml, titles).items()}
