import json

import pytest

from ownership_graph.ledger import BudgetExhausted, CallLedger


def test_ledger_counts_by_group_and_stops(tmp_path):
    led = CallLedger(tmp_path / "calls.json", {"dart": 3}, today=lambda: "2026-10-28")
    led.charge("dart.list")
    led.charge("dart.document")
    led.charge("ftc.group")  # 상한 없는 묶음
    assert led.charge("dart.list") == 3
    with pytest.raises(BudgetExhausted):
        led.charge("dart.otrCprInvstmntSttus")
    data = json.loads((tmp_path / "calls.json").read_text())
    assert data["2026-10-28"] == {"dart.list": 2, "dart.document": 1, "ftc.group": 1}


def test_ledger_resets_next_day(tmp_path):
    day = {"d": "2026-10-28"}
    led = CallLedger(tmp_path / "calls.json", {"dart": 1}, today=lambda: day["d"])
    led.charge("dart.list")
    day["d"] = "2026-10-29"
    assert led.charge("dart.list") == 1
