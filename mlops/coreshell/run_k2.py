"""K2 평가: E3 미검증 2건(목차 후보 제한 로컬 LLM 인코더 + Hybrid BM25·벡터 RRF)을 같은 코드 해시로 두 도메인에서 잰다.
결과 파일에는 합계·비율·95% 구간·p값만 적고 문항 원문은 적지 않는다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

from .adapter import load_adapter, load_corpus
from .core import Index, embed_ollama
from .encoder import encode_llm, encode_rules
from .run_e3 import ALL_OFF, ALL_ON, count, variant
from .run_eval import code_hash, hit


def eval_top3(ix: Index, qs: list[dict], sigs: list[dict], hybrid: bool) -> list[bool]:
    out = []
    for q, s in zip(qs, sigs):
        got = ix.lookup(s, 3, hybrid=hybrid) if not s["abstain"] else {"docs": []}
        out.append(bool(got["docs"]) and hit(got["docs"], q["gold"]))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--adapter", type=Path, required=True)
    ap.add_argument("--questions", type=Path, required=True)
    ap.add_argument("--dev-sets", nargs="+", required=True)
    ap.add_argument("--test-sets", nargs="*", default=[])
    ap.add_argument("--llm-model", required=True)
    ap.add_argument("--embed", required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    import numpy as np

    a = load_adapter(args.adapter)
    docs = load_corpus(a)
    qs = [json.loads(x) for x in args.questions.open(encoding="utf-8") if x.strip()]
    for q in qs:
        q.setdefault("scope", "in")

    # 임베딩 캐시 재사용 (run_eval.py 와 동일 해시 규칙)
    embed_fn = lambda t: np.asarray(embed_ollama(args.embed, t), dtype="float32")  # noqa: E731
    texts = [f"{d.title}\n{d.text}"[:1500] for d in docs]
    args.cache.mkdir(parents=True, exist_ok=True)
    cf = args.cache / f"{hashlib.sha256(json.dumps([args.embed, texts], ensure_ascii=False).encode()).hexdigest()[:16]}.npy"
    t0 = time.perf_counter()
    cache_hit = cf.exists()
    vectors = np.load(cf) if cache_hit else embed_fn(texts)
    if not cache_hit:
        np.save(cf, vectors)
    embed_sec = round(time.perf_counter() - t0, 2)

    base_ix = Index(a, docs, vectors, embed_fn)
    pick = lambda sets, scope: [i for i, q in enumerate(qs) if q["set"] in sets and q["scope"] == scope]  # noqa: E731
    groups: dict[str, list[int]] = {}
    for s in args.dev_sets:
        idx = pick([s], "in")
        if idx:
            groups[f"dev:{s}"] = idx
    for s in args.test_sets:
        idx = pick([s], "in")
        if idx:
            groups[f"test:{s}"] = idx

    # 1) 규칙 인코더
    t1 = time.perf_counter()
    sigs_rules = [encode_rules(q["query"], a) for q in qs]
    rules_sec = round((time.perf_counter() - t1) / max(len(qs), 1), 4)

    # 2) 목차 후보 제한 로컬 LLM 인코더 (MedCodER 2단 원칙: 목차 제목 후보 안에서만 standard 선택)
    n_cand = int(a.toc.get("encoder_candidates") or 20)
    t2 = time.perf_counter()
    sigs_llm = []
    for q in qs:
        cands = base_ix.toc_candidates(q["query"], n_cand)
        sigs_llm.append(encode_llm(q["query"], a, args.llm_model, titles=cands))
    llm_sec = round((time.perf_counter() - t2) / max(len(qs), 1), 3)

    # E3 §5.5 기준: abstain=False 고정
    ix_off = variant(base_ix, ALL_OFF)
    ix_e3 = variant(base_ix, {**ALL_ON, "abstain": False})
    ix_e3_notoc = variant(base_ix, {**ALL_ON, "abstain": False, "toc": False})

    base_hits = eval_top3(ix_off, qs, sigs_rules, hybrid=False)
    e3_hits = eval_top3(ix_e3, qs, sigs_rules, hybrid=False)

    matrix = {
        "rules_bm25_toc_off": (ix_off, sigs_rules, False),
        "rules_bm25_toc_on_e3": (ix_e3, sigs_rules, False),
        "rules_rrf_toc_off": (ix_e3_notoc, sigs_rules, True),
        "rules_rrf_toc_on": (ix_e3, sigs_rules, True),
        "llm_toc_bm25_toc_on": (ix_e3, sigs_llm, False),
        "llm_toc_rrf_toc_off": (ix_e3_notoc, sigs_llm, True),
        "llm_toc_rrf_toc_on": (ix_e3, sigs_llm, True),
    }

    results = {}
    for name, (ix, sigs, hyb) in matrix.items():
        h = eval_top3(ix, qs, sigs, hybrid=hyb)
        results[name] = {
            g: {
                "vs_baseline": count(h, idx, base_hits),
                "vs_e3": count(h, idx, e3_hits),
            }
            for g, idx in groups.items()
        }

    out = {
        "domain": a.name,
        "code_sha256": code_hash(),
        "adapter_sha256": hashlib.sha256(args.adapter.read_bytes()).hexdigest()[:16],
        "questions_sha256": hashlib.sha256(args.questions.read_bytes()).hexdigest()[:16],
        "docs": len(docs),
        "llm_model": args.llm_model,
        "embed_model": args.embed,
        "embed_cache_hit": cache_hit,
        "embed_sec": embed_sec,
        "encoders": {
            "rules": {"sec_per_query": rules_sec, "abstain": sum(s["abstain"] for s in sigs_rules)},
            "llm_toc": {
                "sec_per_query": llm_sec,
                "fallback": sum(bool(s.get("fallback")) for s in sigs_llm),
                "abstain": sum(s["abstain"] for s in sigs_llm),
                "nonempty_standard": sum(any(e.get("standard") for e in s["entities"]) for s in sigs_llm),
            },
        },
        "results": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"domain": a.name, "code_sha256": out["code_sha256"], "embed_cache_hit": cache_hit, "llm_sec": llm_sec}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
