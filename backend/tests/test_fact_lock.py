import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shellcore.fact_lock import (  # noqa: E402
    ERR_CONDITION_NUM_MISMATCH,
    ERR_CROSS_POLICY_CONTAM,
    ERR_EXCLUSION_OMISSION,
    ERR_UNSUPPORTED_GUARANTEE,
    verify_humanized_answer,
)


def test_condition_num_mismatch_cases():
    src = ["피보험자가 상해로 입원 시 1일당 10만원을 지급합니다. 수술 시 100만원을 지급합니다. 보장기간은 30일입니다."]
    cases = [
        "통원 시 10만원을 받을 수 있습니다 [1].",
        "입원 시 100만원이 지급됩니다 [1].",
        "입원 시 20만원을 보장합니다 [1].",
        "수술 보장기간은 60일입니다 [1].",
    ]
    for ans in cases:
        res = verify_humanized_answer(src, ans, require_citation=True)
        assert res["passed"] is False, f"expected fail for: {ans}"
        assert ERR_CONDITION_NUM_MISMATCH in res["error_codes"], f"missing code for: {ans} -> {res}"


def test_exclusion_omission_cases():
    cases = [
        ("음주운전으로 인한 사고는 보험금을 지급하지 아니합니다.", "교통사고 치료비 확인이 필요합니다 [1]."),
        ("면책기간 90일 이내 진단 시 보상하지 않습니다.", "암 진단비 90일 기준 확인이 필요합니다 [1]."),
        ("계약 후 1년 미만은 가입금액의 50%만 감액 지급합니다.", "진단 시 50% 지급 안내입니다 [1]."),
        ("특약 대기기간 90일 동안은 보장이 제한됩니다.", "특약 90일 안내입니다 [1]."),
    ]
    for clause, ans in cases:
        res = verify_humanized_answer([clause], ans, require_citation=True)
        assert res["passed"] is False, f"expected fail for: {ans}"
        assert ERR_EXCLUSION_OMISSION in res["error_codes"], f"missing code for: {ans} -> {res}"


def test_unsupported_guarantee_cases():
    src = ["피보험자가 골절로 진단확정 시 약관에 따라 지급합니다."]
    cases = [
        "골절 진단 시 틀림없이 받습니다 [1].",
        "해당 담보는 꼭 보상됩니다 [1].",
        "수술비는 전액 지급됩니다 [1].",
        "서류만 내면 무조건 보장됩니다 [1].",
        "인용 번호 없이 작성한 답변입니다.",
    ]
    for ans in cases:
        res = verify_humanized_answer(src, ans, require_citation=True)
        assert res["passed"] is False, f"expected fail for: {ans}"
        assert ERR_UNSUPPORTED_GUARANTEE in res["error_codes"], f"missing code for: {ans} -> {res}"


def test_cross_policy_contamination_cases():
    src = ["피보험자가 S82 골절로 진단 시 약관에 따라 안내합니다."]
    bad_kcd = verify_humanized_answer(src, "I63 뇌경색 진단 코드가 포함됩니다 [1].", require_citation=True)
    assert bad_kcd["passed"] is False
    assert ERR_CROSS_POLICY_CONTAM in bad_kcd["error_codes"]

    bad_cite = verify_humanized_answer(src, "S82 골절 약관을 확인하세요 [2].", require_citation=True)
    assert bad_cite["passed"] is False
    assert ERR_CROSS_POLICY_CONTAM in bad_cite["error_codes"]


def test_valid_answers_pass():
    src = ["피보험자가 상해로 입원 시 10만원을 지급하며, 고의 사고는 지급하지 아니합니다."]
    ok = verify_humanized_answer(
        src,
        "상해로 입원 시 10만원 기준이 확인되며, 고의 사고는 지급하지 않습니다 [1].",
        require_citation=True,
    )
    assert ok["passed"] is True
    assert ok["error_codes"] == []

    plain_ok = verify_humanized_answer([], "골절 진단 시 확인이 필요한 담보입니다.", require_citation=False)
    assert plain_ok["passed"] is True
    assert plain_ok["error_codes"] == []
