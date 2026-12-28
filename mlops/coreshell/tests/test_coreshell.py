import json
import re
from pathlib import Path

from mlops.coreshell.adapter import load_adapter, load_corpus
from mlops.coreshell.core import Index
from mlops.coreshell.encoder import encode_rules, parse_signal, search_text
from mlops.coreshell.pipeline import run

PKG = Path(__file__).resolve().parents[1]


def toy(tmp_path: Path):
    """어느 도메인도 아닌 합성 규정으로 코어를 확인한다."""
    d = json.loads((PKG / "adapters/public_law.json").read_text(encoding="utf-8"))
    d["corpus"] = {"format": "markdown", "heading": r"##### ", "stop": "## ", "files": [{"name": "동아리규약", "path": "toy.md"}]}
    (tmp_path / "toy.md").write_text("# 규약\n##### 제1조 (회비 환급)\n회비는 가입 후 30일 이내에 탈퇴한 때 돌려준다. 다만, 물품을 받은 사람은 제외한다.\n##### 제2조 (모임)\n모임은 매달 연다.\n## 부칙\n", encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    a = load_adapter(tmp_path / "a.json")
    return a, Index(a, load_corpus(a))


def test_pipeline_returns_source_sentences_with_slots(tmp_path):
    a, ix = toy(tmp_path)
    out = run("탈퇴하면 회비 돌려받나요", ix)
    assert out["docs"][0].startswith("동아리규약 제1조")
    source = ix.docs[0].text
    assert out["evidence"] and all(e["sentence"] in source for e in out["evidence"])
    types = {s["type"] for e in out["evidence"] for s in e["slots"]}
    assert {"threshold", "exception"} <= types


def test_rule_encoder_moves_negated_word(tmp_path):
    a, _ = toy(tmp_path)
    s = encode_rules("환불 말고 모임 일정", a)
    assert [n["surface"] for n in s["negations"]] == ["환불"] and "환불" not in search_text(s)


def test_model_output_cannot_invent_surfaces(tmp_path):
    a, _ = toy(tmp_path)
    raw = json.dumps({"intent": "x", "entities": [{"surface": "탈퇴", "standard": "회원 탈퇴"}, {"surface": "벌금", "standard": "과태료"}]}, ensure_ascii=False)
    s = parse_signal(raw, "탈퇴하면요", a)
    assert [e["surface"] for e in s["entities"]] == ["탈퇴"] and s["intent"] == "unknown"
    assert parse_signal("not json", "q", a) is None


def test_clarification_options_carry_their_source_sentence(tmp_path):
    a, _ = toy(tmp_path)
    (tmp_path / "toy.md").write_text("##### 제1조 (회비 환급)\n회비는 가입 후 30일 이내에 탈퇴하면 돌려준다.\n가입비는 7일 이내에 탈퇴하면 돌려준다.\n", encoding="utf-8")
    ix = Index(a, load_corpus(a))
    out = run("탈퇴하면 회비 돌려받나요", ix)
    assert out["signal"]["missing_slots"] == ["threshold"]
    options = out["clarifications"][0]["options"]
    assert len(options) == 2 and all(o["value"] in o["sentence"] for o in options)
    assert run("가입 후 30일 만에 탈퇴하면 회비 돌려받나요", ix)["clarifications"] == []


def test_unranked_slot_does_not_decide_the_fallback_sentence(tmp_path):
    a, _ = toy(tmp_path)
    a = type(a)(**{**a.__dict__, "slots": (*a.slots, {"type": "who", "pattern": "총무", "keep": True, "rank": False})})
    (tmp_path / "toy.md").write_text("##### 제1조 (회비)\n총무는 모임 장부를 적는다.\n회비는 30일 이내에 낸다.\n", encoding="utf-8")
    docs = load_corpus(a)
    assert [r["sentence"][:3] for r in Index(a, docs).evidence(docs[0], "zzz")] == ["회비는"]


def test_evidence_takes_matching_sentence_and_its_following_exception_only(tmp_path):
    a, _ = toy(tmp_path)
    (tmp_path / "toy.md").write_text("##### 제1조 (이용)\n회비는 탈퇴하면 돌려준다.\n다만, 물품을 받으면 제외한다.\n모임 장소는 5일 이내에 알린다.\n장부는 3년 이상 보관한다.\n", encoding="utf-8")
    docs = load_corpus(a)
    got = [r["sentence"][:2] for r in Index(a, docs).evidence(docs[0], "회비 탈퇴", seeds=1)]
    assert got == ["회비", "다만"]


def test_code_has_no_domain_words():
    words = re.compile("보험|약관|특약|담보|진단|수술|근로|임대|임금|보증금")
    for p in PKG.glob("*.py"):
        assert not words.search(p.read_text(encoding="utf-8")), p.name
