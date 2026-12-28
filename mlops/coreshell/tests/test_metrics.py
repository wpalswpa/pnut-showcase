"""가상의 도서관 규정으로 대리 지표를 확인한다."""
from mlops.coreshell.metrics import depth, measure, measure_passed

HARD = "대출자(연장한 자(대리인 포함)를 포함한다)가 반납하지 아니한 경우에는 대출이 제한되지 않는 것은 아니다."
EASY = "책을 늦게 내요. 그러면 더 못 빌려요."


def test_counts_nesting_negation_passive_and_terms():
    got = measure(HARD, ["대출자", "대리인"])
    assert got["n"] == 1 and got["bracket_depth"] == 2
    assert got["double_negation_ratio"] == 1 and got["passive_ratio"] == 1
    assert got["conditions_per_sentence"] == 1 and got["terms_per_100_words"] > 0


def test_plain_text_scores_lower_and_citation_is_ignored():
    got = measure(EASY + " [1]", ["대출자"])
    assert got == measure(EASY, ["대출자"])
    assert got["n"] == 2 and got["bracket_depth"] == 0 and got["double_negation_ratio"] == 0
    assert got["chars_per_sentence"] < measure(HARD)["chars_per_sentence"]


def test_list_number_and_empty_text():
    assert depth("1) 연체 (가) 분실") == 1
    assert measure("")["n"] == 0


def test_only_gate_passing_text_is_measured():
    adapter = {"slots": [{"type": "period", "pattern": r"\d+일"}], "gate": {"copy_max": 1.0, "require_citation": False}}
    evidence = [{"doc": "규정", "sentence": "자료는 14일 안에 반납해야 한다."}]
    assert measure_passed(evidence, "빌린 것은 14일 안에 돌려주세요.", adapter)["rewrite"]["n"] == 1
    assert measure_passed(evidence, "빌린 것은 30일 안에 돌려주세요.", adapter) is None
