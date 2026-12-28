"""어댑터만 바꿔 같은 코드로 ① 인코더와 ② 검색을 잰다. 결과에는 합계만 적는다.

    python -m mlops.coreshell.run_eval --adapter A.json --questions q.jsonl --models m1 m2 --embed MODEL --out r.json
질문 한 줄: {"id": …, "set": …, "query": …, "gold": [제목(공백 제거)에 맞는 정규식 …]}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from collections import Counter
from math import comb
from pathlib import Path

from .adapter import load_adapter, load_corpus
from .core import Index, embed_ollama
from .decoder import decode_with_repair
from .encoder import encode_llm, encode_rules, ollama, search_text
from .gate import check


def code_hash() -> str:
    h = hashlib.sha256()
    for p in sorted(Path(__file__).parent.glob("*.py")):
        h.update(p.name.encode() + p.read_bytes())
    return h.hexdigest()[:16]


def sign_p(g: int, l: int) -> float:
    return round(min(1.0, 2 * sum(comb(g + l, i) for i in range(min(g, l) + 1)) / 2 ** (g + l)), 3)


def hit(docs, gold: list[str]) -> bool:
    return any(re.search(g, "".join(d.title.split())) for d in docs for g in gold)


JUDGE = """원문 문장들과 그것을 쉽게 옮긴 글을 대조한다. JSON 만 답한다.
{"reversal": 원문의 가능/불가능·부정·예외의 뜻이 반대로 바뀌었으면 true, "omission": 원문에 있는 조건·수치·예외 가운데 결과를 가르는 것이 글에서 빠졌으면 true}"""


def judge(model: str, evidence: list[dict], answer: str) -> dict | None:
    prompt = "원문:\n" + "\n".join(e["sentence"] for e in evidence) + "\n\n옮긴 글:\n" + answer
    try:
        d = json.loads(ollama(model, JUDGE, prompt))
        return {"reversal": d.get("reversal") is True, "omission": d.get("omission") is True}
    except (ValueError, AttributeError):
        return None


def decode_eval(ix: Index, qs: list[dict], signals: list[dict], limit: int, judges: list[str], log: list | None = None) -> dict:
    """③: 검색된 근거를 1회 생성 + 게이트 + 1회 재생성. 게이트를 넘은 글만 심판에게 보낸다. 재생성이 게이트를 쓰므로 통과율은 독립 지표가 아니다."""
    rows, kinds = [], Counter()
    order = sorted(range(len(qs)), key=lambda i: hashlib.sha256(qs[i]["id"].encode()).hexdigest())  # 문항을 고르지 않는 고정 순서
    for i in order:
        if len(rows) >= limit:
            break
        docs = [] if signals[i]["abstain"] else ix.search(search_text(signals[i]), 1)
        evidence = [e for d in docs for e in ix.evidence(d, search_text(signals[i]))]
        if not evidence:
            continue
        got = decode_with_repair(qs[i]["query"], evidence, ix.a)
        first = check(evidence, got["text"], ix.a) if got["attempts"] == 1 else {"passed": False}
        kinds.update({m.split(":")[0] for m in got["missing"]})
        verdicts = {m: judge(m, evidence, got["text"]) for m in judges} if got["passed"] else {}
        if log is not None:
            log.append({"id": qs[i]["id"], "evidence": evidence, **got, "verdicts": verdicts})
        size = (len(evidence), sum(len(e["sentence"]) for e in evidence))
        rows.append({"size": size, "first_pass": first["passed"], "passed": got["passed"], "verdicts": verdicts})
    passed = [r for r in rows if r["passed"]]
    flagged = lambda key: sum(any(v and v[key] for v in r["verdicts"].values()) for r in passed)  # noqa: E731
    return {"model": ix.a.decoder.get("model"), "n": len(rows), "passed_first": sum(r["first_pass"] for r in rows), "passed_after_repair": len(passed),
            "evidence_sentences": round(sum(r["size"][0] for r in rows) / max(len(rows), 1), 2), "evidence_chars": round(sum(r["size"][1] for r in rows) / max(len(rows), 1)),
            "failed_by_kind": dict(kinds), "judges": judges, "judged_passed": len(passed), "reversal_any_judge": flagged("reversal"), "omission_any_judge": flagged("omission"),
            "by_judge": {m: {k: sum(bool(r["verdicts"].get(m) and r["verdicts"][m][k]) for r in passed) for k in ("reversal", "omission")} for m in judges},
            "unjudged": sum(any(v is None for v in r["verdicts"].values()) for r in passed)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--adapter", type=Path, required=True)
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--models", nargs="*", default=[])
    ap.add_argument("--embed")
    ap.add_argument("--decode", type=int, default=0, help="③ 을 돌릴 근거 수")
    ap.add_argument("--judges", nargs="*", default=[])
    ap.add_argument("--cache", type=Path, default=Path(".coreshell_cache"))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--dump", type=Path, help="문항별 검색 결과와 ③ 글. 원문이 들어 있을 수 있으니 Git 밖에 둔다")
    args = ap.parse_args()
    a = load_adapter(args.adapter)
    docs = load_corpus(a)
    qs = [json.loads(x) for x in args.questions.open(encoding="utf-8") if x.strip()]
    missing = [q["id"] for q in qs if not hit(docs, q["gold"])]  # 정답 문서가 코퍼스에 없는 문항은 누구도 못 맞힌다
    vectors = embed = None
    if args.embed:
        import numpy as np
        embed = lambda t: np.asarray(embed_ollama(args.embed, t), dtype="float32")  # noqa: E731
        texts = [f"{d.title}\n{d.text}"[:1500] for d in docs]
        args.cache.mkdir(parents=True, exist_ok=True)
        f = args.cache / f"{hashlib.sha256(json.dumps([args.embed, texts], ensure_ascii=False).encode()).hexdigest()[:16]}.npy"
        vectors = np.load(f) if f.exists() else embed(texts)
        np.save(f, vectors)
    ix = Index(a, docs, vectors, embed)
    hits, enc, kept, dump = {}, {}, {}, []
    for model in [None, *args.models]:
        name = model or "rules"
        t = time.perf_counter()
        signals = [encode_llm(q["query"], a, model) if model else encode_rules(q["query"], a) for q in qs]
        enc[name] = {"sec_per_query": round((time.perf_counter() - t) / len(qs), 3), "fallback": sum(bool(s.get("fallback")) for s in signals), "abstain": sum(s["abstain"] for s in signals)}
        kept[name] = signals
        dump += [{"id": q["id"], "encoder": name, "query": q["query"], "signal": s, "docs": [d.title for d in ix.search(search_text(s), 3)] if not s["abstain"] else []} for q, s in zip(qs, signals)]
        for mode in ("bm25", "rrf") if args.embed else ("bm25",):
            hits[(name, mode)] = [(not s["abstain"]) and hit(ix.search(search_text(s), 3, mode == "rrf"), q["gold"]) for q, s in zip(qs, signals)]
    base = hits[("rules", "bm25")]
    sets = sorted({q["set"] for q in qs})
    res = []
    for (name, mode), h in hits.items():
        for s in sets:
            idx = [i for i, q in enumerate(qs) if q["set"] == s]
            g, l = sum(h[i] and not base[i] for i in idx), sum(base[i] and not h[i] for i in idx)
            res.append({"encoder": name, "retrieval": mode, "set": s, "hit3": sum(h[i] for i in idx), "n": len(idx), "gain": g, "loss": l, "p": sign_p(g, l)})
    out = {"domain": a.name, "code_sha256": code_hash(), "adapter_sha256": hashlib.sha256(args.adapter.read_bytes()).hexdigest()[:16],
           "questions_sha256": hashlib.sha256(args.questions.read_bytes()).hexdigest()[:16], "docs": len(docs), "gold_not_in_corpus": len(missing), "encoders": enc, "results": res}
    if args.decode:
        out["decode"] = decode_eval(ix, qs, kept[args.models[0] if args.models else "rules"], args.decode, args.judges, dump)
    if args.dump:
        args.dump.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in dump), encoding="utf-8")
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
