"""가상의 도서관 이용 규정으로 게이트·디코더를 확인한다(LLM 호출 없음)."""
from mlops.coreshell.decoder import clarify, decode, decode_atomic, decode_with_repair
from mlops.coreshell.gate import check

ADAPTER = {
    "slots": [
        {"type": "period", "pattern": r"\d+\s*(?:일|개월|년)", "keep": True},
        {"type": "money", "pattern": r"\d+\s*원", "keep": True},
        {"type": "limit", "pattern": r"이내|초과", "keep": True, "synonyms": {"이내": ["안에"]}},
    ],
    "gate": {"copy_ngram": 8, "copy_max": 0.65, "ignore_patterns": [r"\(발행 \d+년\)"],
             "polarity": [{"name": "불가", "source": ["할 수 없"], "answer": ["할 수 없", "안 됩"]}],
             "forbidden": [r"무조건"]},
}
EVIDENCE = [{
    "doc": "이용 규정", "slots": [{"type": "period", "value": "14일"}],
    "sentence": "(발행 2001년) 대출 자료는 14일 이내에 반납해야 하며, 연체한 이용자는 1,000원을 내기 전까지 새로 대출할 수 없다.",
}]
GOOD = "빌린 책은 14일 안에 돌려주세요. 늦으면 1000원을 낼 때까지 더 빌리면 안 됩니다. [1]"


def missing(text):
    return check(EVIDENCE, text, ADAPTER)["missing"]


def test_faithful_rewrite_passes():
    assert missing(GOOD) == []


def test_changed_value_is_both_missing_and_fabricated():
    found = missing(GOOD.replace("14일", "114일"))
    assert "slot:period:14일" in found
    assert "fabricated:period:114일" in found


def test_lost_negation_forbidden_word_and_citation():
    found = missing("14일 안에 돌려주세요. 1000원을 내면 무조건 빌려 드립니다.")
    assert {"polarity:불가", "forbidden:무조건", "citation:none"} <= set(found)
    assert "citation:out_of_range:2" in missing(GOOD.replace("[1]", "[2]"))


def test_verbatim_copy_is_blocked():
    assert any(m.startswith("copy:") for m in missing(EVIDENCE[0]["sentence"] + " [1]"))


def test_no_evidence_never_calls_llm():
    def fail(_):
        raise AssertionError("호출되면 안 됨")

    assert decode("질문", [], ADAPTER, llm=fail) == ""
    assert check([], GOOD, ADAPTER)["passed"] is False


def test_repair_runs_once_and_receives_problems():
    calls = []
    drafts = iter(["14일 안에 돌려주세요. [3]", GOOD])

    def llm(messages):
        calls.append(messages)
        return next(drafts)

    result = decode_with_repair("언제까지 돌려줘야 해?", EVIDENCE, ADAPTER, llm=llm)
    assert result["passed"] and result["attempts"] == 2 and len(calls) == 2
    assert "1000원" in calls[1][-1]["content"]
    assert "[3]" not in calls[1][1]["content"]  # 문서가 하나면 번호를 [1] 로 바로잡는다


def test_clarify_asks_only_when_sources_diverge():
    adapter = {"slots": [{"type": "period", "pattern": r"\d+일", "ask": True, "label": "빌린 기간"},
                         {"type": "money", "pattern": r"\d+원"}]}
    evidence = [{"doc": d, "sentence": "", "slots": [{"type": "period", "value": v}, {"type": "money", "value": v}]}
                for d, v in (("일반", "14일"), ("참고", "7일"))]
    asked = clarify("언제까지 돌려줘야 해?", evidence, adapter)
    assert [c["slot"] for c in asked] == ["period"]
    assert [o["value"] for o in asked[0]["options"]] == ["14일", "7일"] and "빌린 기간" in asked[0]["question"]
    assert clarify("14일 빌렸어", evidence, adapter) == []
    assert clarify("언제까지야", evidence[:1], adapter, missing_slots=["period"]) == []


ROLES = {"gate": {"require_citation": False, "copy_max": 1.0,
                  "subject_roles": {"회원": ["회원", "이용자"], "사서": ["사서"], "보호자": ["보호자"]}}}
RULE = [{"doc": "규정", "sentence": "회원은 사서에게 분실 사실을 알려야 한다. 보호자의 동의가 있으면 연장할 수 있다."}]


def subjects(text):
    return [m for m in check(RULE, text, ROLES)["missing"] if m.startswith("subject:")]


def test_subject_paraphrase_passes():
    assert subjects("이용자는 잃어버린 일을 사서께 알려야 해요. 보호자의 동의가 있다면 연장할 수 있어요.") == []


def test_subject_swaps_are_caught():
    assert subjects("사서는 회원에게 분실 사실을 알려야 해요. 보호자의 동의가 있으면 연장할 수 있어요.")
    assert subjects("회원은 사서에게 분실 사실을 알려야 해요. 회원의 동의가 있으면 연장할 수 있어요.")
    assert "subject:missing:보호자" in subjects("회원은 사서에게 분실 사실을 알려야 해요.")


def test_compound_noun_is_not_an_actor():
    assert subjects("회원은 사서에게 알려야 해요. 보호자의 동의가 있으면 연장돼요. 회원카드가 필요해요.") == []


def test_atomic_keeps_one_unit_per_sentence_and_falls_back_to_source():
    evidence = EVIDENCE + [{"doc": "별표", "slots": [], "sentence": "예약 도서는 7일 동안 보관한다."}]

    def llm(messages):
        return GOOD if "14일 이내에" in messages[0]["content"] else "예약한 책은 맡아 둬요. [1]"

    got = decode_atomic("질문", evidence, ADAPTER, llm=llm)
    assert len(got["units"]) == 2 and not got["passed"]
    assert got["text"].splitlines()[1] == "예약 도서는 7일 동안 보관한다. [2]"
    assert got["draft"].splitlines()[1].endswith("[2]")
