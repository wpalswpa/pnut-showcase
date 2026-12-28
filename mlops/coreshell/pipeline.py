"""① → ② → ③. decode=False 면 ② 의 원문 근거까지만 돌려준다. 이 경로는 실행 중 LLM 문장 생성을 하지 않는다(③ 은 render)."""
from __future__ import annotations

from .core import Index
from .decoder import clarify, render
from .encoder import encode_llm, encode_rules, search_text


def run(query: str, index: Index, model: str | None = None, k: int = 3, hybrid: bool = False, decode: bool = False) -> dict:
    a = index.a
    titles = None
    if model and a.on("toc") and a.toc.get("encoder_candidates"):
        titles = index.toc_candidates(query, int(a.toc["encoder_candidates"]))
    signal = encode_llm(query, a, model, titles=titles) if model else encode_rules(query, a)
    empty = {"signal": signal, "docs": [], "evidence": [], "split": {"principle": [], "exceptions": []}, "clarifications": [],
             "references": {"attached": [], "unresolved": []}, "answer": None}
    if signal["abstain"]:
        return {**empty, "abstain_reason": "encoder"}
    text = search_text(signal)
    look = index.lookup(signal, k, hybrid)
    if not look["docs"]:
        return {**empty, "abstain_reason": look["abstain_reason"], "grounding": look["grounding"]}
    docs = look["docs"]
    split = index.evidence_split(docs[0], text)
    evidence = split["principle"] + split["exceptions"]
    refs = index.references(docs[0], evidence)
    # 되묻는 것은 원문이 갈리고(clarify) 질문에 그 종류의 값이 없을 때(missing_slots)뿐이다
    asks = [c for c in clarify(query, evidence, a, signal["missing_slots"]) if c["slot"] in signal["missing_slots"]]
    for ask in asks:  # 값만 보이면 무엇의 값인지 알 수 없다. 그 값이 든 원문 문장을 붙인다
        for o in ask["options"]:
            o["sentence"] = next(e["sentence"] for e in evidence if e["doc"] == o["doc"] and any(s["value"] == o["value"] for s in e["slots"]))
    if look["version_ask"]:
        v = look["version_ask"]
        label = a.version.get("label", "version")
        asks.append({"slot": "version", "question": a.version.get("question", "{label}?").replace("{label}", label),
                     "options": [{"value": x, "doc": v["title"]} for x in v["options"]]})
    out = {"signal": signal, "docs": [d.id for d in docs], "evidence": evidence, "split": split, "clarifications": asks,
           "references": {"attached": [d.id for d in refs["attached"]], "unresolved": refs["unresolved"]},
           "answer": None, "abstain_reason": None, "grounding": look["grounding"]}
    if decode:
        got = render(query, split, a, refs, asks, index.glossary())
        # 게이트를 못 넘으면 고정 칸 글을 내지 않는다. answer 가 None 이면 화면은 evidence 의 원문 문장을 보여 준다
        out |= {"answer": got["text"] if got["gate"]["passed"] else None, "fields": got["fields"], "status": got["status"], "gate": got["gate"]}
    return out
