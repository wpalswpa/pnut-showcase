#!/usr/bin/env python3
"""처음 보는 148문항을 고칠 때 보는 74문항(dev)과 판정에만 쓰는 74문항(test)으로 나눈다. 결과에는 id 만 있다.

    python3 mlops/eval/split_unseen.py --items .../unseen/items.jsonl [--check]
비슷한 질문(여러 보험사가 같은 질문을 올린 것)은 한 덩어리로 묶어 같은 쪽에 둔다. 규칙과 seed 는 unseen_split_rules.json.
서비스 답·정오답은 읽지 않는다. --check 는 저장된 파일과 같은지만 본다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "unseen_split_v1.json"


def grams(q: str, strip: str) -> set[str]:
    t = re.sub(strip, "", re.sub(r"[^가-힣a-z0-9]", "", q.lower()))
    return {t[i:i + 2] for i in range(len(t) - 1)}


def clusters(items: list[dict], rule: dict) -> list[list[str]]:
    """두 글자 겹침(합집합 기준)이 기준 이상이면 잇는다. 이어진 것은 모두 한 덩어리다."""
    g = {i["id"]: grams(i["question"], rule["strip"]) for i in items}
    root = {i: i for i in g}

    def top(x: str) -> str:
        while root[x] != x:
            x = root[x]
        return x
    ids = sorted(g)
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            if g[a] and g[b] and len(g[a] & g[b]) / len(g[a] | g[b]) >= rule["similar"]:
                root[top(b)] = top(a)
    out: dict[str, list[str]] = {}
    for i in ids:
        out.setdefault(top(i), []).append(i)
    return [out[k] for k in sorted(out)]


def everyday(item: dict, rule: dict) -> bool:
    return item["asks_cover"] and not item["named_in_question"] and not re.search(rule["everyday"]["terms"], re.sub(r"\s+", "", item["question"]))


def split(items: list[dict], rule: dict) -> dict:
    """덩어리를 섞어 앞에서부터 74개를 채우기를 되풀이하고, 문항 종류가 가장 고르게 나뉜 것을 쓴다."""
    by = {i["id"]: i for i in items}
    kinds = {"실손의료비": lambda i: "실손의료비" in i["labels"], "면책 확인 문항": lambda i: i["trap"], "일상어": lambda i: everyday(i, rule),
             "보상되는지 묻는 문항": lambda i: i["asks_cover"], "담보 이름 있음": lambda i: i["named_in_question"]}
    tag = {k: {i for i in by if f(by[i])} for k, f in kinds.items()}
    cl, rng, half, best = clusters(items, rule), random.Random(rule["seed"]), len(items) // 2, None
    for _ in range(rule["tries"]):
        rng.shuffle(cl)
        dev: set[str] = set()
        for c in cl:
            if len(dev) + len(c) <= half:
                dev |= set(c)
        if len(dev) != half:
            continue
        gap = sum(abs(2 * len(dev & t) - len(t)) for t in tag.values())
        if best is None or gap < best[0]:
            best = (gap, dev)
    assert best, "74개로 채우지 못했다"
    dev = best[1]
    return {"version": "unseen_split_v1", "seed": rule["seed"],
            "note": "dev 는 고칠 때 보는 문항, test 는 판정에만 쓴다. test 문항의 질문·답·정오답을 고칠 때 열지 않는다",
            "ids_sha256": hashlib.sha256("\n".join(sorted(by)).encode()).hexdigest(),
            "counts": {s: {"전체": len(ids), **{k: len(ids & t) for k, t in tag.items()}} for s, ids in (("dev", dev), ("test", set(by) - dev))},
            "same_side_groups": sum(len(c) > 1 for c in cl), "dev": sorted(dev), "test": sorted(set(by) - dev), "everyday": sorted(tag["일상어"])}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", type=Path, required=True)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    items = [json.loads(x) for x in a.items.open(encoding="utf-8") if x.strip()]
    known = {q["id"] for q in json.loads((HERE / "unseen_faq_v1.json").read_text(encoding="utf-8"))["questions"]}
    assert {i["id"] for i in items} == known, "문항이 unseen_faq_v1.json 과 다르다"
    got = split(items, json.loads((HERE / "unseen_split_rules.json").read_text(encoding="utf-8")))
    if a.check:
        same = got == json.loads(OUT.read_text(encoding="utf-8"))
        print("같음" if same else "다름")
        return 0 if same else 1
    OUT.write_text(json.dumps(got, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: got[k] for k in ("counts", "same_side_groups")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
