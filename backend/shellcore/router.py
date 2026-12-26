"""상황 사전이 못 알아들은 질문을 담보 주제로 보내는 작은 분류기(ARCHITECTURE 2.13).

학습은 mlops/train/train_router.py 가 하고, 여기서는 숫자만 든 backend/data/coverage_router.json 을 읽어 순수 파이썬으로 계산한다.
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

MODEL_FILE = Path(__file__).resolve().parents[1] / "data" / "coverage_router.json"
GATE_FILE = MODEL_FILE.with_name("intent_gate.json")
NONE = "none"
ABSTAIN = "abstain"


def grams(text: str) -> list[str]:
    out: list[str] = []
    for w in re.findall(r"[가-힣a-z0-9]+", text.lower()):
        w = f" {w} "
        out += [w[i:i + n] for n in range(1, 5) for i in range(len(w) - n + 1) if w[i:i + n].strip()]
    return out


class Router:
    def __init__(self, model: dict[str, Any]) -> None:
        self.classes = model["classes"]
        self.bias = model["bias"]
        self.scale = model["scale"]
        self.threshold = model.get("threshold", 0.3)
        self.min_none_gap = model.get("min_none_gap", 0.17)
        self.terms = {t: i for i, t in enumerate(model["terms"])}
        self.idf, self.weights = model["idf"], model["weights"]

    def scores(self, query: str) -> dict[str, float]:
        tf = {self.terms[g]: (1 + math.log(n)) * self.idf[self.terms[g]] for g, n in Counter(grams(query)).items() if g in self.terms}
        norm = math.sqrt(sum(v * v for v in tf.values())) or 1.0
        z = list(self.bias)
        for j, v in tf.items():
            for c, w in enumerate(self.weights[j]):
                z[c] += w * self.scale * v / norm
        top = max(z)
        e = [math.exp(x - top) for x in z]
        return {c: x / sum(e) for c, x in zip(self.classes, e)}

    def none_prob(self, query: str) -> float:
        """«해당 없음» 확률. 낱말 검색 및 동음이의어 상황 매칭 거절에 쓴다."""
        return self.scores(query).get(NONE, 0.0)

    def topics(
        self,
        query: str,
        threshold: float | None = None,
        limit: int = 3,
        min_none_gap: float | None = None,
    ) -> list[str]:
        """가능성이 큰 주제 셋까지. 1위가 «해당 없음» 이거나 문턱·none 격차에 못 미치면 비운다."""
        p = sorted(self.scores(query).items(), key=lambda x: -x[1])
        th = self.threshold if threshold is None else threshold
        gap = self.min_none_gap if min_none_gap is None else min_none_gap
        none_score = dict(p).get(NONE, 0.0)
        if p[0][0] == NONE or p[0][1] < th or (p[0][1] - none_score) < gap:
            return []
        return [c for c, v in p[:limit + 1] if c != NONE and v >= p[0][1] * 0.2][:limit]


@lru_cache(maxsize=1)
def load_router() -> Router | None:
    """모델 파일이 없거나 PNUT_ROUTER=0 이면 쓰지 않는다. 그래도 사전 검색은 그대로 된다."""
    if os.environ.get("PNUT_ROUTER") == "0" or not MODEL_FILE.is_file():
        return None
    return Router(json.loads(MODEL_FILE.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def load_intent_gate() -> Router | None:
    """앞단 거절 게이트(ARCHITECTURE 2.18). PNUT_INTENT_GATE=1 이고 모델 파일이 있을 때만 쓴다."""
    if os.environ.get("PNUT_INTENT_GATE") != "1" or not GATE_FILE.is_file():
        return None
    return Router(json.loads(GATE_FILE.read_text(encoding="utf-8")))


def should_abstain(query: str, exp: dict[str, Any]) -> bool:
    """보험과 무관한 질문인가. 상황 사전·담보 이름·주의 문구가 맞은 질문은 거절하지 않는다."""
    gate = load_intent_gate()
    if not gate or exp["matched_scenarios"] or exp["named_families"] or exp["cautions"]:
        return False
    return gate.scores(query)[ABSTAIN] >= gate.threshold
