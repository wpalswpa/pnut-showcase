"""E3 평가: 같은 코드에 어댑터만 바꿔 두 도메인을 잰다. 결과 파일에는 합계만 적고 문항 글은 적지 않는다.

    python -m mlops.coreshell.run_e3 --adapter A.json --questions q.jsonl --dev-sets dev --test-sets test --out r.json

질문 한 줄: {"id", "set", "query", "gold": [제목(공백 제거) 정규식], "scope": "in"|"out"(없으면 in)}
문턱(abstain_threshold)은 dev 의 범위 안 문항에서만 정한다. 범위 밖 문항은 test 를 셀 때 한 번만 연다.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
from dataclasses import replace
from pathlib import Path

from .adapter import MODULES, load_adapter, load_corpus
from .core import Index
from .decoder import render, unique, verify
from .encoder import encode_rules, search_text
from .pipeline import run
from .run_eval import code_hash, hit, sign_p


def wilson(k: int, n: int, z: float = 1.96) -> list[float]:
    if not n:
        return [0.0, 0.0]
    p, d = k / n, 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)]


def variant(ix: Index, modules: dict, **retrieval) -> Index:
    """색인은 그대로 두고 어댑터 스위치만 바꾼 복사본(문서·BM25 를 다시 만들지 않는다)."""
    v = copy.copy(ix)
    v.a = replace(ix.a, modules=modules, retrieval={**ix.a.retrieval, **retrieval})
    if hasattr(v, "_glossary"):
        del v._glossary
    return v


ALL_ON = {m: True for m in MODULES}
ALL_OFF = {m: False for m in MODULES}


def top3(ix: Index, qs: list[dict], sigs: list[dict]) -> list[bool]:
    out = []
    for q, s in zip(qs, sigs):
        got = ix.lookup(s, 3) if not s["abstain"] else {"docs": []}
        out.append(bool(got["docs"]) and hit(got["docs"], q["gold"]))
    return out


def count(h: list[bool], idx: list[int], base: list[bool] | None = None) -> dict:
    k, n = sum(h[i] for i in idx), len(idx)
    row = {"hit3": k, "n": n, "ci95": wilson(k, n)}
    if base is not None:
        g, l = sum(h[i] and not base[i] for i in idx), sum(base[i] and not h[i] for i in idx)
        row |= {"gain": g, "loss": l, "p": sign_p(g, l)}
    return row


# ---------------- 흔들기(게이트가 잡는지) ----------------

def perturb(text: str, rows: list[dict], a) -> dict[str, str | None]:
    """다섯 가지로 화면 글을 바꾼다. 바꿀 자리가 없으면 None(해당 없음)."""
    out: dict[str, str | None] = {}

    def inside(find, change):  # 인용 문장 안에서만 바꾼다(칸 이름·번호는 건드리지 않는다)
        for r in rows:
            hit_ = find(r["sentence"])
            if hit_:
                return text.replace(r["sentence"], change(r["sentence"], hit_), 1)
        return None
    out["number"] = inside(lambda t: re.search(r"\d+", t), lambda t, m: t[:m.start()] + str(int(m.group(0)) + 7) + t[m.end():])
    pairs = a.gate.get("boundary_words", {})
    out["boundary"] = inside(lambda t: next((k for k in pairs if k in t), None), lambda t, k: t.replace(k, pairs[k][0], 1))
    roles = [x for v in a.gate.get("subject_roles", {}).values() for x in v]

    def swap(t):
        who = next((x for x in roles if x in t), None)
        other = next((x for x in roles if who and x not in who and who not in x), None)
        return (who, other) if who and other else None
    out["subject"] = inside(swap, lambda t, wo: t.replace(wo[0], wo[1], 1))
    always = {s["type"] for s in a.slots if s.get("always")}
    exc = next((r["sentence"] for r in rows if any(s["type"] in always for s in r["slots"])), None)
    out["drop_exception"] = text.replace(exc, "", 1) if exc else None
    neg = next((x for x in ("아니한다", "않는다", "아니합니다", "않습니다", "없다") if x in text), None)
    out["negation"] = text.replace(neg, {"아니한다": "한다", "않는다": "한다", "아니합니다": "합니다", "않습니다": "합니다", "없다": "있다"}[neg], 1) if neg else None
    return out


def decode_stats(ix: Index, qs: list[dict], sigs: list[dict], idx: list[int]) -> dict:
    kinds = ("number", "boundary", "subject", "drop_exception", "negation")
    caught = {k: [0, 0] for k in kinds}
    n = passed = fabricated = exc_total = exc_shown = glossary = 0
    refs = {"attached": 0, "unresolved": 0, "with_refs": 0}
    always = {s["type"] for s in ix.a.slots if s.get("always")}
    for i in idx:
        q, s = qs[i], sigs[i]
        look = ix.lookup(s, 3) if not s["abstain"] else {"docs": []}
        if not look["docs"]:
            continue
        doc = look["docs"][0]
        split = unique(ix.evidence_split(doc, search_text(s)))
        r = ix.references(doc, split["principle"] + split["exceptions"])
        got = render(q["query"], split, ix.a, r, [], ix.glossary())
        n += 1
        passed += got["gate"]["passed"]
        fabricated += any(m.startswith(("fabricated", "boundary", "forbidden")) for m in got["gate"]["missing"])
        all_exc = [x for x in ix.sentences(doc) if any(t["type"] in always for t in ix.slots(x))]
        exc_total += len(all_exc)
        exc_shown += sum(x in got["text"] for x in all_exc)
        glossary += bool(got["fields"]["glossary"])
        refs["attached"] += len(r["attached"])
        refs["unresolved"] += len(r["unresolved"])
        refs["with_refs"] += bool(r["attached"] or r["unresolved"])
        rows = split["principle"] + split["exceptions"]
        allowed = [g["definition"] for g in ix.glossary()]
        for k, bad in perturb(got["text"], rows, ix.a).items():
            if bad is not None and bad != got["text"]:
                caught[k][1] += 1
                caught[k][0] += not verify(rows, bad, ix.a, allowed)["passed"]
    return {"rendered": n, "gate_passed": passed, "fabricated_or_boundary": fabricated,
            "exception_sentences_in_top_doc": exc_total, "exception_sentences_shown": exc_shown,
            "with_glossary": glossary, "references": refs, "perturbation": {k: {"caught": c, "applicable": t} for k, (c, t) in caught.items()}}


def deterministic(ix: Index, qs: list[dict], idx: list[int]) -> dict:
    digests = []
    for _ in range(3):
        outs = [run(qs[i]["query"], ix, decode=True) for i in idx]
        digests.append(hashlib.sha256(json.dumps(outs, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16])
    return {"runs": 3, "queries": len(idx), "identical": len(set(digests)) == 1}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--adapter", type=Path, required=True)
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--dev-sets", nargs="+", required=True)
    ap.add_argument("--test-sets", nargs="*", default=[])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    a = load_adapter(args.adapter)
    docs = load_corpus(a)
    qs = [json.loads(x) for x in args.questions.open(encoding="utf-8") if x.strip()]
    for q in qs:
        q.setdefault("scope", "in")
    sigs = [encode_rules(q["query"], a) for q in qs]
    base_ix = Index(a, docs)
    pick = lambda sets, scope: [i for i, q in enumerate(qs) if q["set"] in sets and q["scope"] == scope]  # noqa: E731
    dev_in, test_in, test_out = pick(args.dev_sets, "in"), pick(args.test_sets, "in"), pick(args.test_sets, "out")
    groups = {"dev_in": dev_in, **({"test_in": test_in} if test_in else {})}

    off = variant(base_ix, ALL_OFF)
    base = top3(off, qs, sigs)
    # 문턱: dev 범위 안 문항 가운데 Top-3 를 맞힌 것의 근거 비율 최솟값(그보다 낮을 때만 거절). dev 만 본다
    noabs = variant(base_ix, {**ALL_ON, "abstain": False})
    dev_hits = [i for i in dev_in if not sigs[i]["abstain"] and hit(noabs.lookup(sigs[i], 3)["docs"], qs[i]["gold"])]
    ground = [noabs.lookup(sigs[i], 3)["grounding"] for i in dev_hits]
    cut = round(min(ground) - 1e-6, 6) if ground else None
    on = variant(base_ix, ALL_ON, abstain_threshold=cut)

    configs = {"baseline_all_off": off, "all_on": on}
    for m in MODULES:
        configs[f"only_{m}"] = variant(base_ix, {**ALL_OFF, m: True}, abstain_threshold=cut)
        configs[f"all_on_minus_{m}"] = variant(base_ix, {**ALL_ON, m: False}, abstain_threshold=cut)
    table = {name: {g: count(top3(ix, qs, sigs), idx, base) for g, idx in groups.items()} for name, ix in configs.items()}

    out = {"domain": a.name, "code_sha256": code_hash(), "adapter_sha256": hashlib.sha256(args.adapter.read_bytes()).hexdigest()[:16],
           "questions_sha256": hashlib.sha256(args.questions.read_bytes()).hexdigest()[:16], "docs": len(docs),
           "gold_not_in_corpus": sum(1 for i in dev_in + test_in if not hit(docs, qs[i]["gold"])),
           "versions": len({d.effective_from for d in docs if d.effective_from}), "glossary_terms": len(on.glossary()),
           "encoder": "rules", "retrieval": "bm25", "abstain_threshold_from_dev": cut, "dev_hits_used_for_threshold": len(dev_hits),
           "top3": table}

    # 거절: test 에서 한 번만. 범위 안 손실과 범위 밖 거절, 같은 수를 아무렇게나 거절했을 때의 기대값
    if test_in or test_out:
        idx = test_in + test_out
        abst = [i for i in idx if sigs[i]["abstain"] or not on.lookup(sigs[i], 3)["docs"]]
        noabs_hit = {i for i in test_in if not sigs[i]["abstain"] and hit(noabs.lookup(sigs[i], 3)["docs"], qs[i]["gold"])}
        k, out_n = len(abst), len(test_out)
        out["abstain_test"] = {"n_in": len(test_in), "n_out": out_n, "abstained": k,
                               "abstained_out": sum(i in test_out for i in abst), "abstained_in": sum(i in test_in for i in abst),
                               "in_scope_loss": sum(i in noabs_hit for i in abst),
                               "random_expected_out": round(k * out_n / len(idx), 2) if idx else 0,
                               "random_expected_in_loss": round(k * len(noabs_hit) / len(idx), 2) if idx else 0}
    out["decode"] = {g: decode_stats(on, qs, sigs, idx) for g, idx in groups.items()}
    out["decode_split_off"] = {g: decode_stats(configs["all_on_minus_split"], qs, sigs, idx) for g, idx in groups.items()}
    out["determinism"] = deterministic(on, qs, dev_in + test_in + test_out)
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("domain", "code_sha256", "abstain_threshold_from_dev")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
