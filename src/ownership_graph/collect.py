"""DART 수집: 집단별 상장 계열회사의 사업보고서 본문(계열회사 관련 장)과 타법인 출자현황.

순서
1. 집단 대표회사의 사업보고서에서 '계열회사 현황(상세)' 표를 읽어 국내 계열회사 목록을 얻는다.
2. 그중 상장사를 corpCode 목록과 이름으로 잇는다.
3. 상장사마다 사업보고서 원본(document.xml)과 타법인 출자현황(otrCprInvstmntSttus)을 받는다.

기업집단현황공시(연 1회, 대표회사용)는 ``collect_disclosure`` 가 집단마다 한 건씩 받는다.

이미 받은 파일은 다시 받지 않는다. 하루 상한에 닿으면 받은 데까지 두고 멈추며, 다음 날 같은
명령을 실행하면 이어 받는다.
"""

from __future__ import annotations

import gzip
import json
import re
import tomllib
from pathlib import Path

from ownership_graph.config import Settings
from ownership_graph.dart import DartClient
from ownership_graph.names import normalize
from ownership_graph.text import report_text

_JURIR = re.compile(r"^\d{10,13}$")
_STOCK = re.compile(r"종목코드\s*(\d{6})")
# '한화비전㈜(舊, 한화인더스트리얼솔루션즈㈜)' 같은 옛 이름 병기
_FORMER = re.compile(r"\((舊|구)[,\s].*?\)|\(종목코드[^)]*\)")


def load_config(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def parse_affiliates(detail_text: str) -> list[dict]:
    """'2. 계열회사 현황(상세)' 평문에서 국내 계열회사 (이름, 법인등록번호, 상장 여부)."""
    out: list[dict] = []
    listed = None
    for line in detail_text.splitlines():
        if line.startswith("나.") or "해외" in line[:20] and out:
            break
        cells = [c.strip() for c in line.split(" | ")]
        if cells[0] in ("상장", "비상장"):
            listed = cells[0] == "상장"
        if len(cells) >= 2 and _JURIR.match(cells[-1].replace("-", "")) and listed is not None:
            out.append({"name": cells[-2], "jurir": cells[-1].replace("-", ""), "listed": listed})
    return out


def pick_annual_report(reports: list[dict], bsns_year: str) -> dict | None:
    """해당 사업연도 사업보고서 중 가장 늦게 접수된 것(기재정정본이 있으면 그것).

    첨부정정·첨부추가는 본문 파일이 없어(document.xml 014) 고르지 않는다.
    """
    pat = re.compile(rf"사업보고서\s*\({bsns_year}\.\d\d\)")
    cands = [r for r in reports if pat.search(r["report_nm"]) and "첨부" not in r["report_nm"]]
    return max(cands, key=lambda r: r["rcept_no"]) if cands else None


def pick_group_disclosure(reports: list[dict]) -> dict | None:
    """기업집단현황공시 중 연 1회 대표회사용. 기재정정본이 있으면 가장 늦게 접수된 것."""
    cands = [
        r
        for r in reports
        if "대규모기업집단현황공시[연1회공시" in r["report_nm"]
        and "(대표회사)" in r["report_nm"]
        and "첨부" not in r["report_nm"]
    ]
    return max(cands, key=lambda r: r["rcept_no"]) if cands else None


class DartCollector:
    def __init__(
        self, settings: Settings, client: DartClient, aliases: dict[str, str] | None = None
    ):
        self.s = settings
        self.client = client
        self.aliases = {normalize(k): normalize(v) for k, v in (aliases or {}).items()}
        self.root = settings.raw_dir / "dart"
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "docs").mkdir(exist_ok=True)
        (self.root / "invest").mkdir(exist_ok=True)
        settings.text_dir.mkdir(parents=True, exist_ok=True)
        self.reports_path = self.root / "reports.json"
        self.reports = (
            json.loads(self.reports_path.read_text(encoding="utf-8"))
            if self.reports_path.exists()
            else {}
        )
        codes = client.corp_codes(settings.state_dir / "CORPCODE.xml")
        # 같은 이름의 상장 이력이 둘 이상이면(합병 전 법인 등) 최근에 갱신된 것을 쓴다
        self.listed: dict[str, dict] = {}
        self.by_stock: dict[str, dict] = {}
        for c in codes:
            key = normalize(c["corp_name"])
            if c["stock_code"] and c["modify_date"] >= self.listed.get(key, {}).get(
                "modify_date", ""
            ):
                self.listed[key] = c
            if c["stock_code"]:
                self.by_stock[c["stock_code"]] = c

    def _save_reports(self) -> None:
        self.reports_path.write_text(
            json.dumps(self.reports, ensure_ascii=False, indent=1), encoding="utf-8"
        )

    def corp_for(self, name: str) -> dict | None:
        """이름 → 상장사. 표에 종목코드를 함께 적은 집단(예: '씨제이(주) (종목코드 001040)')은 종목코드로 잇는다."""
        m = _STOCK.search(name)
        if m and m.group(1) in self.by_stock:
            return self.by_stock[m.group(1)]
        key = normalize(_FORMER.sub("", name))
        return self.listed.get(self.aliases.get(key, key))

    def annual_report(self, corp: dict) -> dict | None:
        code = corp["corp_code"]
        if code not in self.reports:
            year = int(self.s.bsns_year)
            reps = self.client.annual_reports(code, f"{year + 1}0101", f"{year + 1}1231")
            self.reports[code] = pick_annual_report(reps, self.s.bsns_year) or {}
            self._save_reports()
        return self.reports[code] or None

    def _document(self, rcept_no: str) -> str:
        """공시서류 원본. gzip 으로 보관하고 다시 받지 않는다."""
        raw = self.root / "docs" / f"{rcept_no}.xml.gz"
        if not raw.exists():
            files = self.client.document(rcept_no)
            main = files.get(f"{rcept_no}.xml") or max(files.values(), key=len)
            raw.write_bytes(gzip.compress(main))
        return gzip.decompress(raw.read_bytes()).decode("utf-8", errors="replace")

    def report_sections(self, corp: dict, group: str) -> dict | None:
        """사업보고서 원본을 받아(gzip 보관) 계열회사 관련 장을 평문으로 저장한다."""
        out = self.s.text_dir / f"{corp['corp_code']}.json"
        if out.exists():
            return json.loads(out.read_text(encoding="utf-8"))
        rep = self.annual_report(corp)
        if rep is None:
            return None
        xml = self._document(rep["rcept_no"])
        doc = {
            "corp_code": corp["corp_code"],
            "corp_name": corp["corp_name"],
            "group": group,
            "rcept_no": rep["rcept_no"],
            "report_nm": rep["report_nm"],
            "sections": report_text(xml),
        }
        out.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return doc

    def investments(self, corp: dict) -> list[dict] | None:
        path = self.root / "invest" / f"{corp['corp_code']}.json"
        if not path.exists():
            rows = self.client.report_items(
                "otrCprInvstmntSttus.json", corp["corp_code"], self.s.bsns_year
            )
            path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        return json.loads(path.read_text(encoding="utf-8"))

    def _representative(self, group: dict) -> dict:
        rep = self.corp_for(group["representative"])
        if rep is None:
            raise RuntimeError(
                f"{group['name']}: 대표회사 {group['representative']} 를 corpCode 에서 찾지 못함"
            )
        return rep

    def collect_disclosure(self, group: dict) -> dict:
        """지정년도의 기업집단현황공시 원본. 고른 공시는 raw/dart/disclosures.json 에 적는다."""
        path = self.root / "disclosures.json"
        index = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        name = group["name"]
        if name not in index:
            year = self.s.present_ym[:4]
            reports = self.client.group_disclosures(
                self._representative(group)["corp_code"], f"{year}0501", f"{year}1231"
            )
            picked = pick_group_disclosure(reports)
            if picked is None:
                raise RuntimeError(f"{name}: {year}년 기업집단현황공시(대표회사용) 없음")
            index[name] = {k: picked[k] for k in ("rcept_no", "report_nm", "rcept_dt")}
            path.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
        self._document(index[name]["rcept_no"])
        return {"group": name, **index[name]}

    def collect_group(self, group: dict) -> dict:
        name = group["name"]
        rep = self._representative(group)
        doc = self.report_sections(rep, name)
        if doc is None:
            raise RuntimeError(f"{name}: {rep['corp_name']} {self.s.bsns_year} 사업보고서 없음")
        affiliates = parse_affiliates(doc["sections"].get("2. 계열회사 현황(상세)", ""))
        listed = [a for a in affiliates if a["listed"]]
        resolved, unresolved = [], []
        for a in listed:
            corp = self.corp_for(a["name"])
            (resolved if corp else unresolved).append({**a, **(corp or {})})
        for a in resolved:
            self.report_sections(a, name)
            self.investments(a)
        summary = {
            "group": name,
            "representative": rep["corp_name"],
            "affiliates_domestic": len(affiliates),
            "listed": len(listed),
            "listed_resolved": [a["corp_code"] for a in resolved],
            "listed_unresolved": [a["name"] for a in unresolved],
        }
        (self.root / f"affiliates_{name}.json").write_text(
            json.dumps(
                {"summary": summary, "affiliates": affiliates}, ensure_ascii=False, indent=1
            ),
            encoding="utf-8",
        )
        return summary
