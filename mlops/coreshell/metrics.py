"""인지부채의 대리 지표. 글의 겉모양만 세며 사람의 이해도를 잰 것이 아니다. 하드 게이트를 통과한 글에만 쓴다.

규칙은 한국어 문법 표지뿐이고, 전문용어 목록은 호출하는 쪽(어댑터)이 넘긴다.
"""
from __future__ import annotations

import re

from .gate import CITATION_RE, SENTENCE_END, check, squash

OPEN, CLOSE = "([{「『《〈（", ")]}」』》〉）"
CONDITION = re.compile(r"경우|(?<=[할한될된일인을는])\s?때|(?:으|하|되|라|다|이|았|었)면(?=[\s,.]|$)|거나|다만|단,|[는은]\s?한(?=[\s,.]|$)")
NEGATION = re.compile(r"않|아니|(?<![가-힣])(?:안|못)(?=\s)|없|지\s?말|불가|제외")
PASSIVE = re.compile(r"되(?:어|며|고|는|지|었)|[된됩될됨됐]|[아어해여]지(?:[는며고게]|\s|ㅂ|$)|[아어해여]집니다|[아어해여]진|당하|당합|받게\s?[되됩됨]")


def sentences(text: str) -> list[str]:
    body = CITATION_RE.sub("", text or "")
    return [s.strip() for s in re.split(SENTENCE_END, body) if s and squash(s).strip(".")]


def depth(sentence: str) -> int:
    level = deepest = 0
    for ch in sentence:
        if ch in OPEN:
            level += 1
            deepest = max(deepest, level)
        elif ch in CLOSE:
            level = max(level - 1, 0)  # «1)» 같은 목록 번호의 닫는 괄호는 깊이를 내리지 않는다
    return deepest


def measure(text: str, terms: tuple | list = ()) -> dict:
    """문장 단위 값의 평균. 반환의 n 은 문장 수이며, 0 이면 나머지는 0 이다."""
    rows = sentences(text)
    n = len(rows)
    words = sum(len(s.split()) for s in rows)
    hits = sum(squash(s).count(squash(t)) for s in rows for t in terms)
    mean = lambda f: round(sum(map(f, rows)) / n, 3) if n else 0.0  # noqa: E731
    return {
        "n": n,
        "chars_per_sentence": mean(lambda s: len(squash(s))),
        "words_per_sentence": mean(lambda s: len(s.split())),
        "bracket_depth": mean(depth),
        "conditions_per_sentence": mean(lambda s: len(CONDITION.findall(s))),
        "terms_per_100_words": round(100 * hits / words, 3) if words else 0.0,
        "double_negation_ratio": mean(lambda s: len(NEGATION.findall(s)) >= 2),
        "passive_ratio": mean(lambda s: bool(PASSIVE.search(s))),
    }


def measure_passed(evidence: list[dict], text: str, adapter, terms: tuple | list = ()) -> dict | None:
    """게이트를 모두 통과한 글만 원문 근거와 짝지어 잰다. 통과하지 못하면 None."""
    if not check(evidence, text, adapter)["passed"]:
        return None
    source = "\n".join(e.get("sentence", "") for e in evidence)
    return {"source": measure(source, terms), "rewrite": measure(text, terms)}
