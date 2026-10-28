"""회사 이름 정규화. 출처마다 표기가 달라(``삼성SDI`` / ``삼성에스디아이(주)`` / ``삼성에스디아이㈜``)
같은 회사를 같은 키로 묶는다.

- 법인 형태 표기(주식회사, (주), ㈜, (유), 유한회사 등)를 지운다.
- 로마자 대문자는 한글 읽기로 바꾼다(SDI → 에스디아이). 등기상 이름이 한글 읽기인 경우가 많다.
- 공백·가운뎃점·괄호를 지운다.
"""

from __future__ import annotations

import re
import unicodedata

_LETTERS = {
    "A": "에이", "B": "비", "C": "씨", "D": "디", "E": "이", "F": "에프", "G": "지",
    "H": "에이치", "I": "아이", "J": "제이", "K": "케이", "L": "엘", "M": "엠", "N": "엔",
    "O": "오", "P": "피", "Q": "큐", "R": "알", "S": "에스", "T": "티", "U": "유",
    "V": "브이", "W": "더블유", "X": "엑스", "Y": "와이", "Z": "지",
}  # fmt: skip

_FORMS = re.compile(
    r"\((舊|구)[,\s].*?\)|\(종목코드[^)]*\)|농업회사법인|"
    r"주식회사|유한책임회사|유한회사|합자회사|합명회사|\(주\)|\(유\)|\(유한\)|\(합\)|㈜|㈐|"
    r"\bco\.?,?\s*ltd\.?|\binc\.?|\bcorp(oration)?\.?|\bllc\b|\bltd\.?|\bgmbh\b",
    re.I,
)
_DROP = re.compile(r"[\s·.,()\[\]{}'\"/\-]")


def normalize(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "")
    s = _FORMS.sub("", s)
    # 대문자 약어만 한글 읽기로 바꾼다(E&A → 이앤에이). 'Holdings' 같은 일반 단어는 소문자로 둔다.
    s = s.replace("&", "앤")
    s = re.sub(r"[A-Z]+(?![a-z])", lambda m: "".join(_LETTERS[c] for c in m.group(0)), s)
    s = s.lower()
    return _DROP.sub("", s)


def display_name(name: str) -> str:
    """질문에 쓰는 표시 이름: 법인 형태 표기만 지우고 나머지 표기는 그대로 둔다."""
    s = unicodedata.normalize("NFKC", name or "")
    s = re.sub(r"주식회사|유한회사|\(주\)|\(유\)|㈜|농업회사법인", "", s)
    s = re.sub(r"\((舊|구)[,\s].*?\)|\(종목코드[^)]*\)", "", s)
    return re.sub(r"\s+", " ", s).strip()
