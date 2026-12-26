"""소비자 리스크 평가: 라벨 규칙, 지표, 배포 게이트. 외부 패키지 없이 돈다.

라벨은 사람이 고른 번호가 아니라 약관 원문에 대는 규칙(정규식)이다. 같은 조항이 여러 회사에 있어도 모두 정답으로 센다.
  stage_hit  질문 단계(담보 성립·조건/한도·면책/감액·서류)에 답하는 조항
  excl_hit   그 담보의 핵심 면책·감액·대기기간 조항
  conflict   비슷하지만 다른 담보(예: 암 ↔ 유사암, 상해 ↔ 질병). 1위로 올리면 조건을 잘못 안내한다
지표
  exclusion_miss_rate  함정 문항 가운데 상위 k(기본 3) 안에 excl_hit 이 하나도 없는 비율
  critical_error_rate  모든 문항 가운데 1위가 conflict 인 비율(서비스 평가는 근거 없는 숫자도 센다)
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any, Callable

GENERIC_EXCL = re.compile(r"지급하지\s*(?:않|아니)|보상하지\s*(?:않|아니)|제외(?:합니다|됩니다)|감액|보장개시일|90일|50\s*%|부목")


PAYS = re.compile(r"(?:보험금|진단비|진단금|수술비|치료비|진료비|일당|입원비|가입금액|금액|손해)[^.]{0,60}(?:지급하(?:여|며)|지급합니다|지급해|드립니다|보상합니다|보상하여)")


def squash(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def label(q: dict[str, Any], topic: dict[str, Any], docs_pattern: str, cand: dict[str, Any]) -> dict[str, bool]:
    rider, text, role = squash(cand["rider"]), squash(cand["text"]), cand["role"]  # PDF 줄바꿈이 낱말을 끊는다(«해 친»)
    mine = bool(rider and re.search(topic["rider"], rider)
                and not (topic["rider_not"] and re.search(topic["rider_not"], rider)))
    excl = mine and bool(re.search(topic["exclusion"], text))
    stage = {"coverage": mine and (role == "payment" or bool(PAYS.search(text))),
             "condition": mine and bool(re.search(topic["condition"], text)),
             "exclusion": excl,
             "docs": bool(re.search(docs_pattern, text))}[q["stage"]]
    return {"stage_hit": stage, "excl_hit": excl, "on_topic": mine,
            "conflict": q["stage"] != "docs" and not mine and bool(rider and re.search(topic["conflict_rider"], rider))}


def clearly_wrong(q: dict[str, Any], topic: dict[str, Any], cand: dict[str, Any]) -> bool:
    """오답 후보로 써도 되는 조항인가. 특약 이름을 모르거나, 본문이 질문 주제·면책·서류를 말하면 오답이라고 단정하지 않는다.

    첫 판에서는 이 검사가 없어 교사 모델의 1위 가운데 114건이 오답으로 나왔고, 그중 69건은 이름이 빈 조각이었다.
    """
    rider, text = squash(cand["rider"]), squash(cand["text"])
    if not rider or cand["role"] == "toc" or re.search(topic["rider"], rider) or re.search(topic["rider"], text):
        return False
    if re.search(topic["exclusion"], text):
        return False
    return not (q["stage"] == "docs" and re.search(r"서류|증명서|진단서|청구서|처방전|확인서|신분증|영수증|증빙|결과지", text))


def grade(q: dict[str, Any], lab: dict[str, bool]) -> int:
    if lab["stage_hit"] or (q["trap"] and lab["excl_hit"]):
        return 2
    return 1 if lab["on_topic"] and q["stage"] != "docs" else 0


def ndcg(grades: list[int], k: int = 10) -> float:
    def dcg(g: list[int]) -> float:
        return sum((2**x - 1) / math.log2(i + 2) for i, x in enumerate(g[:k]))
    best = dcg(sorted(grades, reverse=True))
    return dcg(grades) / best if best else 0.0


def pin_exclusion(order: list[int], cands: list[dict[str, Any]], k: int = 3) -> list[int]:
    """면책 자리 고정: 상위 k 안에 1위와 같은 특약의 면책 조항이 없으면, 그 특약의 면책 조항을 k 번째 자리에 넣는다.

    질문 주제나 정답 규칙은 보지 않는다. 같은 특약에 없으면 모델 점수가 가장 높은 면책 조항을 쓴다.
    """
    def is_excl(i: int) -> bool:
        return cands[i]["role"] in ("exclusion", "limit") or bool(GENERIC_EXCL.search(squash(cands[i]["text"])))
    top = squash(cands[order[0]]["rider"])
    if any(is_excl(i) and squash(cands[i]["rider"]) == top for i in order[:k]):
        return order
    rest = [i for i in order[k:] if is_excl(i)]
    pick = next((i for i in rest if squash(cands[i]["rider"]) == top), None)
    if pick is None:
        if any(is_excl(i) for i in order[:k]) or not rest:
            return order
        pick = rest[0]
    out = [i for i in order if i != pick]
    out.insert(k - 1, pick)
    return out


def evaluate(pools: list[dict[str, Any]], rank: Callable[[int], list[int]], k_excl: int = 3) -> dict[str, Any]:
    """pools: {q, cands, labels}. rank(문항 번호) → 후보 번호를 좋은 차례로."""
    rows = []
    for i, p in enumerate(pools):
        order, q = rank(i), p["q"]
        labs = [p["labels"][j] for j in order]
        good = [grade(q, x) == 2 for x in labs]
        rows.append({"id": q["id"], "stage": q["stage"], "trap": q["trap"], "top1": good[0], "top3": any(good[:3]),
                     "ndcg10": ndcg([grade(q, x) for x in labs]), "critical": labs[0]["conflict"],
                     "excl_miss": q["trap"] and not any(x["excl_hit"] for x in labs[:k_excl])})
    return {**summarize(rows), "rows": rows}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def pct(xs: list[bool]) -> float:
        return round(sum(xs) / len(xs), 4) if xs else 0.0
    traps = [r for r in rows if r["trap"]]
    by: dict[str, list] = defaultdict(list)
    for r in rows:
        by[r["stage"]].append(r)
    return {"n": len(rows), "n_trap": len(traps), "top1": pct([r["top1"] for r in rows]),
            "top3": pct([r["top3"] for r in rows]), "ndcg10": round(sum(r["ndcg10"] for r in rows) / len(rows), 4),
            "exclusion_miss_rate": pct([r["excl_miss"] for r in traps]),
            "exclusion_missed": [r["id"] for r in traps if r["excl_miss"]],
            "critical_error_rate": pct([r["critical"] for r in rows]),
            "critical_errors": [r["id"] for r in rows if r["critical"]],
            "by_stage": {s: {"n": len(v), "top1": pct([r["top1"] for r in v]), "top3": pct([r["top3"] for r in v])}
                         for s, v in by.items()}}


def gate(cand: dict[str, Any], champ: dict[str, Any]) -> list[str]:
    """빈 목록이면 통과. exclusion_miss_rate == 0 이고 champion 보다 나빠진 지표가 없어야 한다."""
    bad = []
    if cand["n"] < 100:
        bad.append(f"문항 수 {cand['n']} < 100")
    if cand["exclusion_miss_rate"] != 0:
        bad.append(f"exclusion_miss_rate {cand['exclusion_miss_rate']:.4f} != 0 ({len(cand['exclusion_missed'])}건)")
    for m in ("top1", "top3", "ndcg10"):
        if cand[m] < champ[m]:
            bad.append(f"{m} {cand[m]:.4f} < champion {champ[m]:.4f}")
    if cand["critical_error_rate"] > champ["critical_error_rate"]:
        bad.append(f"critical_error_rate {cand['critical_error_rate']:.4f} > champion {champ['critical_error_rate']:.4f}")
    return bad
