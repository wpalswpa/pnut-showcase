"""하지 않았다고 말한 행위·치료의 담보를 빼는 일반 규칙(ARCHITECTURE 2.22).

한국어 부정 문법만 코드에 둔다. 병명·담보 이름은 두지 않고, 담보 규칙의 needs 와 담보 이름에 대 본다.
질문 글은 바꾸지 않는다. «잠이 안 와»처럼 담보 조건이 아닌 말의 부정은 아무것도 빼지 않는다.
"""
from __future__ import annotations

import re
from typing import Any

_W = r"(?P<w>[가-힣A-Za-z0-9]+?)"
_JOSA = r"(?:까지는|까지|은|는|이|가|을|를|도|만|에는|에)?"
_ADV = r"(?:\s*(?:아직|따로|전혀|딱히|그냥))?"
_DO = r"(?:하|했|한|할|함|해|받|가(?!입)|갔|간|먹|맞)"  # 앞말을 «했다·받았다» 로 받는 동사
# 앞 낱말(명사)을 부정하는 꼴
_NOUN = tuple(re.compile(p) for p in (
    _W + _JOSA + _ADV + r"\s*(?:말고|빼고|없이|없고|없었|아니고|아니라|아니며|아니었)",
    _W + _JOSA + _ADV + r"\s+(?:안|못)\s*(?=" + _DO + ")",
    _W + r"(?:하|되)지(?:는|도|만)?\s*(?:않|못|말)",
    _W + _JOSA + _ADV + r"\s+(?:하|받|가|맞|먹)지(?:는|도|를)?\s*(?:않|못)",
    _W + r"(?:한|받은|해\s*본|받아\s*본)?\s*적(?:은|이|도)?\s*없",
))
# 동사 자체를 부정하는 꼴(«떼지 않», «안 뽑고»). 어간 한 글자만 잡는다
_VERB = tuple(re.compile(p) for p in (
    r"(?<![가-힣])(?P<w>[가-힣])지(?:는|도|를)?\s*(?:않|못)",
    r"(?<![가-힣])(?:안|못)\s*(?P<w>[가-힣])(?=고|지|았|었|은)",
))
# 양보형(«안 해도», «않아도», «없이도», «말고도»)은 하지 않았다는 말이 아니라 가정·덧붙임이다. 부정 꼴 바로 뒤를 본다
_CONCESSIVE = re.compile(r"[가-힣]{0,3}?(?:[아어여해가와워져려셔켜쳐겨춰]도|더라도|라도)|도")
_CONCESSIVE_PHRASE = re.compile(
    r"(?<![가-힣])(?:안|못)\s*[가-힣]{0,3}?(?:[아어여해가와워져려셔켜쳐겨춰]도|더라도|라도)"
    r"|지(?:는)?\s*(?:않|못)(?:[아]도|았어도|더라도|해도|했어도)|(?:없이|말고)도|없(?:어|었어|더라)도")
_LIGHT = set("하되받가맞먹보")
_GENERIC = {"치료", "진단", "검사", "병원", "보험", "특약", "아직", "따로", "전혀", "딱히", "그냥", "거", "것"}
_CLAIM = ("비", "금", "보험", "특약", "담보")  # «수술비 안 받아져요» 는 치료를 안 했다는 말이 아니다


def negated(query: str) -> tuple[set[str], set[str], str]:
    """(부정된 명사, 부정된 동사 어간, 부정 구절을 지운 나머지 글)."""
    text = re.sub(r"\s+", " ", query or "").strip().lower()
    nouns: set[str] = set()
    verbs: set[str] = set()
    spans: list[tuple[int, int]] = []
    for rx in _NOUN:
        for m in rx.finditer(text):
            w = m.group("w")
            if w not in _GENERIC and not w.endswith(_CLAIM) and not _CONCESSIVE.match(text, m.end()):
                nouns.add(w)
                spans.append(m.span())
    for rx in _VERB:
        for m in rx.finditer(text):
            if m.group("w") not in _LIGHT and not _CONCESSIVE.match(text, m.end()):
                verbs.add(m.group("w"))
                spans.append(m.span())
    rest = list(text)
    for a, b in spans:
        rest[a:b] = " " * (b - a)
    return nouns, verbs, "".join(rest)


def without_concessive(query: str) -> str:
    """양보형 부정 구절을 지운 글. 기존 문구 목록(coverage_rules 의 negations)을 댈 때 쓴다."""
    return _CONCESSIVE_PHRASE.sub(" ", query or "")


def dropped_families(query: str, families: dict[str, Any]) -> set[str]:
    """부정한 말이 담보의 조건(needs)이나 이름에 걸리고, 부정하지 않은 다른 근거가 남지 않은 담보.

    이름에 든 말을 부정했으면(«수술») 그 말이나 이름 밖의 조건이 남아 있을 때만 남긴다.
    이름에 없는 조건을 부정했으면(약 이름, 동사) 이름 밖의 다른 조건이 남아 있을 때만 남긴다.
    """
    nouns, verbs, rest = negated(query)
    out: set[str] = set()
    if not nouns and not verbs:
        return out
    flat = rest.replace(" ", "")
    for name, rule in families.items():
        needs = [n.lower().replace(" ", "") for n in rule.get("needs", [])]
        low = name.lower()
        by_name = {w for w in nouns if len(w) >= 2 and w in low}
        by_need = {n for n in needs if any(n in w for w in nouns) or any(n.startswith(v) for v in verbs)}
        if not by_name and not by_need:
            continue
        other = any(n in flat for n in needs if n not in low)
        same = any(w in flat for w in by_name | by_need)
        if not other and not same:
            out.add(name)
    return out
