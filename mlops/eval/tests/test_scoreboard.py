import datetime as dt
import json
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "mlops" / "eval"))
import scoreboard as sb  # noqa: E402
import split_unseen as su  # noqa: E402

SPLIT = json.loads((ROOT / "mlops/eval/unseen_split_v1.json").read_text(encoding="utf-8"))
FAQ = json.loads((ROOT / "mlops/eval/unseen_faq_v1.json").read_text(encoding="utf-8"))["questions"]


def test_split_covers_every_question_once():
    dev, test = set(SPLIT["dev"]), set(SPLIT["test"])
    assert len(SPLIT["dev"]) == len(SPLIT["test"]) == 74 and not dev & test
    assert dev | test == {q["id"] for q in FAQ} and set(SPLIT["everyday"]) <= dev | test


def test_similar_questions_stay_on_one_side_and_split_repeats():
    rule = {**json.loads((ROOT / "mlops/eval/unseen_split_rules.json").read_text(encoding="utf-8")), "tries": 50}
    words = ["누수 배상", "골절 깁스", "화상 치료", "치아 파절", "입원 일당", "수술 횟수", "벌금 한도", "간병 비용"]
    items = [{"id": f"{n}{k}", "question": f"{w}{'?' * k}", "labels": [], "trap": False, "asks_cover": True, "named_in_question": False}
             for n, w in enumerate(words) for k in range(2)]
    got = su.split(items, rule)
    assert got == su.split(list(reversed(items)), rule)
    assert len(got["dev"]) == 8 and all((f"{n}0" in got["dev"]) == (f"{n}1" in got["dev"]) for n in range(len(words)))


def test_ruler_matches_eval_files_and_stops_on_change():
    ruler = sb.js(sb.RULER)
    sb.check_ruler(ruler)
    with pytest.raises(SystemExit):
        sb.check_ruler({**ruler, "files": {**ruler["files"], sb.FILES[0]: "다름"}})


def test_frozen_names_do_not_follow_rule_edits(monkeypatch):
    sys.path[:0] = [str(ROOT / "mlops/faq")]
    unseen = pytest.importorskip("unseen")
    monkeypatch.setattr(unseen, "names", unseen.names)      # 시험이 끝나면 원래대로
    ruler = sb.js(sb.RULER)
    sb.freeze_names({**ruler, "patterns": {**ruler["patterns"], "시험담보": ["시험용이름"]}})
    assert "시험담보" in unseen.find("시험용이름 특별약관")
    sb.freeze_names(ruler)
    assert unseen.find("시험용이름 특별약관") == {} and "암진단비" in unseen.find("암진단비 특별약관")


class Engine:
    def __init__(self, fails):
        self.fails, self.calls = fails, 0

    def ask(self, query, record):
        assert record is False
        self.calls += 1
        if self.calls <= self.fails:
            logging.getLogger("shellcore").warning("면책 조항 조회 실패(%s)", "OperationalError")
        return {"found": True}


def test_failed_clause_read_is_retried_then_reported(monkeypatch):
    monkeypatch.setattr(sb.time, "sleep", lambda s: None)
    missed = sb.Missed()
    logging.getLogger().addHandler(missed)
    try:
        assert sb.ask(Engine(1), "질문", missed) == {"found": True}
        with pytest.raises(RuntimeError, match="면책 조항"):
            sb.ask(Engine(9), "질문", missed)
    finally:
        logging.getLogger().removeHandler(missed)


def rep(rows, **k):
    return {"commit": "abc", "dirty": [], "backend": "b", "ruler": "r", "errors": 0, "rows": rows,
            "summary": {s: sb.summarize([r for r in rows if r["set"] == s]) for s in {r["set"] for r in rows}}, **k}


def row(i, top3, miss, s="148 dev"):
    return {"set": s, "id": f"pfq-{i}", "answered": True, "ms": 100, "top1": False, "top3": top3, "trap": True, "miss": miss}


def test_table_counts_gains_and_losses_without_ids():
    a, b = [row(1, False, True), row(2, True, False), row(3, False, True)], [row(1, True, False), row(2, False, False), row(3, True, True)]
    assert sb.flips(a, b, "top3")[:2] == (2, 1) and sb.flips(a, b, "miss")[:2] == (0, 1)
    t = sb.table([rep(a), rep(b)], [a, b], [])
    assert "1 → 2/3" in t and "+2 / -1" in t and "pfq-" not in t


def test_quiet_hours_and_mixed_rulers(tmp_path):
    assert sb.quiet(dt.time(1, 30)) and sb.quiet(dt.time(6, 59)) and not sb.quiet(dt.time(7, 0)) and not sb.quiet(dt.time(1, 29))
    for n, r in (("a", "r1"), ("b", "r2")):
        (tmp_path / f"{n}.json").write_text(json.dumps(rep([row(1, True, False)], ruler=r)), encoding="utf-8")
    with pytest.raises(SystemExit, match="기준"):
        sb.show(type("A", (), {"runs": [tmp_path / "a.json", tmp_path / "b.json"], "live": []}))


def test_148_is_split_into_loss_and_fixed_amount_rows():
    rows = [{"set": f"148 {side}", "id": i} for side in ("dev", "test") for i in SPLIT[side]]
    got = [r["set"] for r in sb.scope_rows(rows)]
    assert got.count("148 dev 실손(참고)") + got.count("148 test 실손(참고)") == 76
    assert got.count("148 dev 정액담보") + got.count("148 test 정액담보") == got.count("148 정액담보(dev+test)") == 72
    assert "148 정액담보(dev+test)" in sb.TEST_SETS
    assert "148 정액담보(dev+test)" not in [r["set"] for r in sb.scope_rows(rows[:74])]
