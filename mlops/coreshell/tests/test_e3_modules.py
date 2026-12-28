"""E3 모듈마다 합성 규정으로 확인한다. 평가 문항의 글은 쓰지 않는다(어느 도메인도 아닌 동아리 규약)."""
import json
import os
import re
from dataclasses import replace
from pathlib import Path

import pytest

from mlops.coreshell import decoder
from mlops.coreshell.adapter import MODULES, load_adapter, load_corpus
from mlops.coreshell.core import Index
from mlops.coreshell.decoder import render, verify
from mlops.coreshell.encoder import encode_rules, parse_signal
from mlops.coreshell.pipeline import run

PKG = Path(__file__).resolve().parents[1]


def club(tmp_path: Path, files: dict[str, str], **extra):
    d = json.loads((PKG / "adapters/public_law.json").read_text(encoding="utf-8"))
    d["corpus"] = {"format": "markdown", "heading": r"##### ", "stop": "## ", "files": [{"name": n, "path": f"{n}.md"} for n in files]}
    d.update(extra)
    for n, body in files.items():
        (tmp_path / f"{n}.md").write_text(body, encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    a = load_adapter(tmp_path / "a.json")
    return a, Index(a, load_corpus(a))


RULES = ("##### 제1조 (회비 환급)\n회비는 가입 후 30일 이내에 탈퇴한 때 돌려준다.\n모임 장소는 총무가 정한다.\n장부는 3년 동안 보관한다.\n"
         "다만, 물품을 받은 사람은 제외한다.\n##### 제2조 (모임)\n모임은 매달 연다. 장소는 제1조에 따른다.\n"
         "##### 제3조 (장부)\n장부에는 회비 회비 회비 환급 환급 내역을 적는다.\n##### 제4조 (정의)\n«정회원»이란 회비를 낸 사람을 말한다.\n## 부칙\n")


# ---------- 1. 목차 먼저 찾기 ----------
def test_toc_stage_puts_title_candidates_before_body_matches(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES}, toc={"stage1_k": 1})
    assert ix.toc_candidates("회비 환급", 1) == ["규약 제1조 (회비 환급)"]
    assert ix.search("회비 환급", 1)[0].title == "규약 제1조 (회비 환급)"


def test_encoder_keeps_only_terms_found_in_toc(tmp_path):
    a, _ = club(tmp_path, {"규약": RULES})
    raw = json.dumps({"intent": "x", "entities": [{"surface": "탈퇴", "standard": "회비 환급"}, {"surface": "회비", "standard": "회원 비용"}]}, ensure_ascii=False)
    s = parse_signal(raw, "탈퇴하면 회비는", a, titles=["규약 제1조 (회비 환급)"])
    assert [e["standard"] for e in s["entities"]] == ["회비 환급", ""]


# ---------- 2. 판본(시점) ----------
OLD = "---\n시행일자: 2020-01-01\n---\n##### 제1조 (회비 환급)\n회비는 30일 이내에 탈퇴한 때 돌려준다.\n## 부칙\n"
NEW = "---\n시행일자: 2024-01-01\n---\n##### 제1조 (회비 환급)\n회비는 14일 이내에 탈퇴한 때 돌려준다.\n## 부칙\n"
VERSION = {"from": "시행일자", "query_year": r"((?:19|20)\d{2})\s*년", "label": "적용 시점", "question": "{label}?"}


def test_version_filter_and_time_question(tmp_path):
    a, ix = club(tmp_path, {"규약": OLD, "규약 ": NEW}, version=VERSION, encoder={**json.loads((PKG / "adapters/public_law.json").read_text(encoding="utf-8"))["encoder"], "constraint": r"(?:19|20)\d{2}\s*년"})
    assert {d.effective_from for d in ix.docs} == {"2020-01-01", "2024-01-01"}
    got = ix.lookup(encode_rules("2021년에 탈퇴하면 회비 환급", a))
    assert [d.effective_from for d in got["docs"]] == ["2020-01-01"] and got["version_ask"] is None
    ask = ix.lookup(encode_rules("탈퇴하면 회비 환급", a))["version_ask"]
    assert ask and ask["options"] == ["2020-01-01", "2024-01-01"]
    assert run("탈퇴하면 회비 환급", ix)["clarifications"][-1]["slot"] == "version"
    off = Index(replace(a, modules={"version": False}), ix.docs)
    assert off.lookup(encode_rules("탈퇴하면 회비 환급", a))["version_ask"] is None


# ---------- 3. 원칙·예외 나누기, 부정어 ----------
def test_split_collects_far_exception_sentences(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES})
    doc = ix.docs[0]
    on = ix.evidence_split(doc, "탈퇴 회비", seeds=1)
    assert [r["sentence"][:2] for r in on["principle"]] == ["회비"] and [r["sentence"][:2] for r in on["exceptions"]] == ["다만"]
    off = Index(replace(a, modules={"split": False}), ix.docs).evidence_split(doc, "탈퇴 회비", seeds=1)
    assert off["exceptions"] == []  # 끄면 바로 뒤 문장만 보는 E2b 와 같다(떨어진 단서를 놓친다)


def test_negated_word_pushes_matching_titles_back(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES}, retrieval={"negation_penalty": True})
    s = encode_rules("장부 말고 회비 환급 모임", a)
    assert [n["surface"] for n in s["negations"]] == ["장부"]
    titles = [d.title for d in ix.lookup(s, k=4)["docs"]]
    assert titles.index("규약 제3조 (장부)") == len(titles) - 1


# ---------- 4. 근거가 약하면 내지 않기 ----------
def test_low_grounding_abstains(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES}, retrieval={"abstain_threshold": 0.3}, modules={"abstain": True})
    assert ix.lookup(encode_rules("우주선 발사 허가 절차와 회비", a))["abstain_reason"] == "low_grounding"  # 문서가 걸려도 덮는 비율이 낮다
    assert ix.lookup(encode_rules("탈퇴하면 회비 환급", a))["abstain_reason"] is None
    off = Index(replace(a, modules={"abstain": False}), ix.docs)
    assert off.lookup(encode_rules("우주선 발사 허가 절차와 회비", a))["abstain_reason"] is None


# ---------- 5. 참조 따라가기 ----------
REFS = {"pattern": r"제\d+조(?:의\d+)?", "target": "{group} {0}"}


def test_references_attach_and_report_unresolved(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES.replace("제1조에 따른다.", "제1조에 따르고 제9조를 본다.")}, refs=REFS)
    doc = next(d for d in ix.docs if "제2조" in d.title)
    rows = [{"sentence": s} for s in ix.sentences(doc)]
    got = ix.references(doc, rows)
    assert [d.title for d in got["attached"]] == ["규약 제1조 (회비 환급)"] and got["unresolved"] == ["제9조"]
    assert Index(replace(a, modules={"refs": False}), ix.docs).references(doc, rows) == {"attached": [], "unresolved": []}


# ---------- 6. 고정 칸 출력과 게이트 ----------
GLOSSARY = {"status": "draft", "from_corpus": {"title": "정의", "term": r"«(?P<term>[^»]+)»이란"}}


def test_render_quotes_verbatim_and_gate_catches_perturbations(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES.replace("회비는 가입 후", "정회원의 회비는 가입 후")}, glossary=GLOSSARY,
                 templates={"principle": {"label": "적용 원칙", "status": "draft"}})
    assert [g["term"] for g in ix.glossary()] == ["정회원"] and ix.glossary()[0]["status"] == "draft"
    split = ix.evidence_split(ix.docs[0], "탈퇴 회비", seeds=1)
    got = render("q", split, a, glossary=ix.glossary())
    assert got["gate"]["passed"], got["gate"]
    assert got["text"].startswith("[적용 원칙]") and got["status"]["principle"] == "draft"
    assert "«정회원»이란 회비를 낸 사람을 말한다." in got["text"]
    rows = split["principle"] + split["exceptions"]
    allowed = [g["definition"] for g in ix.glossary()]
    for bad in (got["text"].replace("30일", "60일"), got["text"].replace("이내", "이후"), got["text"].replace("다만, 물품을 받은 사람은 제외한다.", ""),
                got["text"].replace("제외한다", "포함한다"), got["text"] + "\n총 90일 이상이면 돌려준다."):
        assert not verify(rows, bad, a, allowed)["passed"], bad


def test_pipeline_decode_has_no_runtime_generation(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("실행 중 생성 호출")
    monkeypatch.setattr(decoder, "ollama", boom)
    a, ix = club(tmp_path, {"규약": RULES})
    out = run("탈퇴하면 회비 돌려받나요", ix, decode=True)
    assert out["gate"]["passed"] and out["answer"]
    assert all(e["sentence"] in out["answer"] for e in out["evidence"])


def test_gate_boundary_word_swap(tmp_path):
    from mlops.coreshell.gate import boundary_mismatches
    pairs = {"이내": ["초과", "이후"], "이상": ["미만", "이하"]}
    assert boundary_mismatches("30일 이내에 돌려준다", "30일 초과에 돌려준다", pairs) == ["boundary:30일:이내->초과"]
    assert boundary_mismatches("30일 이내에 돌려준다", "30일 이내에 돌려준다", pairs) == []


# ---------- 공통 ----------
def test_module_names_are_fixed(tmp_path):
    with pytest.raises(ValueError):
        club(tmp_path, {"규약": RULES}, modules={"unknown": False})
    assert set(MODULES) == {"toc", "version", "split", "negation", "abstain", "refs"}


def test_rule_path_is_deterministic(tmp_path):
    a, ix = club(tmp_path, {"규약": RULES}, refs=REFS, glossary=GLOSSARY, toc={"stage1_k": 2}, retrieval={"abstain_threshold": 0.2})
    qs = ["탈퇴하면 회비 돌려받나요", "모임 장소 누가 정하나요", "장부 말고 회비", "우주선 발사"]
    runs = [json.dumps([run(q, ix, decode=True) for q in qs], ensure_ascii=False, sort_keys=True, default=str) for _ in range(3)]
    assert runs[0] == runs[1] == runs[2]


def _adapter_words() -> set[str]:
    words = set()
    for p in (PKG / "adapters").glob("*.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        for k, v in d["gate"].get("subject_roles", {}).items():
            words |= {k, *v}
        for s in d["slots"]:
            for k, v in s.get("synonyms", {}).items():
                words |= {k, *v}
            words |= set(s.get("examples", []))
        words |= {f["name"] for f in d["corpus"].get("files", [])}
        words |= {e["term"] for e in d.get("glossary", {}).get("entries", [])}
    return {w for w in words if len(w) >= 2}


def test_code_has_no_adapter_words():
    words = _adapter_words()
    assert words
    for p in PKG.glob("*.py"):
        src = p.read_text(encoding="utf-8")
        assert not [w for w in words if w in src], p.name


@pytest.mark.skipif(not os.environ.get("CORESHELL_EVAL_QUERIES"), reason="평가 문항 파일은 저장소 밖에 있다")
def test_slot_examples_do_not_overlap_eval_queries():
    qs = [json.loads(line)["query"] for line in Path(os.environ["CORESHELL_EVAL_QUERIES"]).read_text(encoding="utf-8").splitlines() if line.strip()]
    flat = lambda t: re.sub(r"\s+", "", t)  # noqa: E731
    grams = {flat(q)[i:i + 8] for q in qs for i in range(max(len(flat(q)) - 7, 0))}
    for p in (PKG / "adapters").glob("*.json"):
        d = json.loads(p.read_text(encoding="utf-8"))
        for s in d["slots"]:
            for ex in s.get("examples", []):
                e = flat(ex)
                assert not any(e[i:i + 8] in grams for i in range(max(len(e) - 7, 0))), (p.name, ex)


def test_gate_catches_change_when_sentence_repeats():
    rows = [{"doc": "d", "sentence": "회비는 30일 이내에 돌려준다."}, {"doc": "d", "sentence": "회비는 30일 이내에 돌려준다."},
            {"doc": "d", "sentence": "다만, 30일 이내에 돌려준다."[4:]}]
    a = {"slots": [], "gate": {}}
    split = {"principle": rows[:2], "exceptions": rows[2:]}
    got = render("q", split, a)
    assert got["gate"]["passed"] and got["text"].count("회비는 30일 이내에 돌려준다.") == 1
    assert not verify(rows, got["text"].replace("회비는 30일 이내에 돌려준다.", "회비는 60일 이내에 돌려준다."), a)["passed"]
