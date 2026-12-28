"""③ 디코더의 하드 게이트. 도메인에 속한 낱말은 모두 어댑터에서 받는다.

check() 는 윤문 글을 원문 근거(evidence)와 대조해 세 가지를 본다.
  1. 원문 사실: 근거에 없는 슬롯 값을 지어내지 않았는가, 부정·예외 표현이 사라지지 않았는가,
     금지 표현이 없는가, 인용 번호가 근거 범위 안인가
  2. 슬롯 보존: keep 슬롯 값이 빠짐없이 남았는가
  3. 복사율: 윤문 글의 n-gram 중 원문 그대로인 비율이 상한 이하인가
  4. 주체 대조: 윤문 문장마다 가장 닮은 원문 문장과 (행위자, 문장 안의 역할) 쌍을 견줘 다른 사람으로 바뀌지 않았는가

통과는 «조건이 모두 남았다»는 보증이 아니다. 슬롯 규칙에 없는 조건의 누락은 잡지 못한다.

evidence = [{"doc": str, "sentence": str, "slots": [{"type": str, "value": str}]}]
어댑터에서 읽는 값:
  slots: [{"type", "pattern", "keep", "synonyms": {원문 값: [허용 표현]}}]
  gate:  {"copy_ngram": 8, "copy_max": 0.65, "require_citation": true,
          "ignore_patterns": [정규식],   # 슬롯으로 세지 않을 원문 조각(약칭 정의 등)
          "polarity": [{"name", "source": [표현], "answer": [표현]}],
          "forbidden": [정규식],
          "subject_roles": {역할 이름: [원문·윤문에 쓰이는 표현]},
          "subject_optional": [윤문에서 빠져도 되는 역할],
          "boundary_words": {원래 말: [바뀌면 안 되는 말]}}   # 수치 바로 뒤의 경계어(E3)
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

CITATION_RE = re.compile(r"\[(\d+)\]")


def field(adapter: Any, key: str, default: Any = None) -> Any:
    """어댑터가 dict 이든 객체이든 같은 방식으로 읽는다."""
    value = adapter.get(key) if isinstance(adapter, dict) else getattr(adapter, key, None)
    return default if value is None else value


def squash(text: str) -> str:
    """공백과 숫자 자릿점을 없애 표기 차이를 무시한다."""
    return re.sub(r"\s+", "", re.sub(r"(?<=\d),(?=\d{3})", "", text or ""))


def documents(evidence: list[dict]) -> list[str]:
    """인용 번호 [n] 의 n 은 이 목록의 순서(1부터)다."""
    return list(dict.fromkeys(e.get("doc", "") for e in evidence))


def _values(pattern: str, text: str) -> set[str]:
    plain = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    return {squash(m.group(0)) for m in re.finditer(pattern, plain)}


def _source_text(evidence: list[dict], adapter: Any) -> str:
    text = "\n".join(e.get("sentence", "") for e in evidence)
    for pattern in field(adapter, "gate", {}).get("ignore_patterns", []):
        text = re.sub(pattern, "", text)
    return text


def copy_ratio(source: str, text: str, n: int = 8) -> float:
    src, out = squash(source), squash(CITATION_RE.sub("", text))
    if len(out) < n:
        return 0.0
    return sum(out[i:i + n] in src for i in range(len(out) - n + 1)) / (len(out) - n + 1)


# 조사는 언어 규칙이라 여기 둔다. S=주어·화제, O=목적어, D=받는 쪽, G=소유
CASES = (("에게서", "D"), ("에게", "D"), ("한테", "D"), ("께서", "S"), ("께", "D"), ("은", "S"), ("는", "S"), ("이", "S"), ("가", "S"),
         ("을", "O"), ("를", "O"), ("의", "G"))
NEUTRAL = ("와", "과", "나", "도", "만", "로", "으로", "인", "일", "또는", "및", "이나", "이며", "이고", "라", "께도", "부터", "까지", "에")
SENTENCE_END = r"(?<=다\.)\s*|(?<=요\.)\s*|(?<=[?!])\s+|(?=[①-⑳])|\n+"


def _mentions(text: str, roles: dict) -> tuple[list[tuple[str, str]], str]:
    """(역할, 격) 목록과, 행위자 자리를 @ 로 가린 글. 뒤에 다른 낱말이 붙은 합성어는 행위자로 세지 않는다."""
    names = sorted(((w, role) for role, words in roles.items() for w in words), key=lambda x: -len(x[0]))
    if not names:
        return [], text
    owner = {squash(w): role for w, role in names}
    pattern = "|".join(r"\s?".join(map(re.escape, w.split())) for w, _ in names)
    found: list[tuple[str, str]] = []

    def take(m: re.Match) -> str:
        rest = text[m.end():]
        rest = rest[2:] if rest.startswith("님들") else rest[1:] if rest[:1] in ("님", "들") else rest
        case = next((c for particle, c in CASES if rest.startswith(particle)), "")
        if not case and re.match("[가-힣]", rest) and not rest.startswith(NEUTRAL):
            return m.group(0)
        found.append((owner[squash(m.group(0))], case))
        return "@"

    return found, re.sub(pattern, take, text)


def _bigrams(text: str) -> set[str]:
    flat = squash(text)
    return {flat[i:i + 2] for i in range(len(flat) - 1)}


def subject_mismatches(source: str, body: str, roles: dict, optional: tuple | list = ()) -> list[str]:
    """행위자를 가린 글끼리 닮은 정도로 짝을 지으므로, 바꿔 놓은 행위자가 짝짓기에 영향을 주지 않는다."""
    split = lambda t: [x for x in re.split(SENTENCE_END, t) if x and x.strip()]  # noqa: E731
    src = [_mentions(s, roles) for s in split(source)]
    everyone = {r for pairs, _ in src for r, _ in pairs}
    grams = [_bigrams(masked) for _, masked in src]
    out: list[str] = []
    answered: set[str] = set()
    for sentence in split(body):
        pairs, masked = _mentions(sentence, roles)
        answered |= {r for r, _ in pairs}
        if not pairs or not src:
            out += [f"subject:fabricated:{r}" for r, _ in pairs]
            continue
        mine = _bigrams(masked)
        best = max(range(len(src)), key=lambda i: 2 * len(mine & grams[i]) / (len(mine) + len(grams[i]) or 1))
        theirs = src[best][0]
        here = {r for r, _ in theirs}
        had = Counter(r for r, _ in theirs)
        has = Counter(r for r, _ in pairs)
        short = had - has
        for role, case in pairs:
            if role not in everyone:
                out.append(f"subject:fabricated:{role}")
            elif role not in here:
                out.append(f"subject:moved:{role}")
            elif has[role] > had[role] and short:
                out.append(f"subject:swapped:{role}")
            elif case and (role, case) not in theirs and any(c == case and r != role for r, c in theirs):
                out.append(f"subject:swapped:{role}")
    out += [f"subject:missing:{r}" for r in sorted(everyone - answered - set(optional))]
    return list(dict.fromkeys(out))


def boundary_mismatches(source: str, body: str, pairs: dict) -> list[str]:
    """수치 뒤 경계어가 바뀌었는지. 원문의 (수치, 경계어) 쌍과 같은 수치를 쓴 글의 경계어를 견준다."""
    if not pairs:
        return []
    words = sorted({w for k, v in pairs.items() for w in [k, *v]}, key=len, reverse=True)
    pat = re.compile(r"(\d+(?:[.,]\d+)?)\s*([^\d\s]{0,6}?)\s*(" + "|".join(map(re.escape, words)) + ")")
    src = {(m.group(1), m.group(2)): m.group(3) for m in pat.finditer(source)}
    out = []
    for m in pat.finditer(body):
        was = src.get((m.group(1), m.group(2)))
        if was and m.group(3) != was and m.group(3) in pairs.get(was, []):
            out.append(f"boundary:{m.group(1)}{m.group(2)}:{was}->{m.group(3)}")
    return list(dict.fromkeys(out))


def check(evidence: list[dict], text: str, adapter: Any) -> dict:
    """반환: {"passed": bool, "missing": [문제 표지], "copy_ratio": float}"""
    if not evidence:
        return {"passed": False, "missing": ["no_evidence"], "copy_ratio": 0.0}
    if not (text or "").strip():
        return {"passed": False, "missing": ["empty"], "copy_ratio": 0.0}
    config = field(adapter, "gate", {})
    source = _source_text(evidence, adapter)
    # 문서 이름의 숫자를 윤문 글이 옮겨 적는 것은 지어낸 값이 아니다
    known = source + "\n" + "\n".join(documents(evidence))
    body = CITATION_RE.sub("", text)
    flat = squash(body)
    missing: list[str] = []

    for rule in field(adapter, "slots", []):
        kind, pattern = rule["type"], rule["pattern"]
        synonyms = {squash(k): v for k, v in rule.get("synonyms", {}).items()}
        found = _values(pattern, body)
        allowed = _values(pattern, known)
        allowed |= {squash(word) for words in synonyms.values() for word in words}
        missing += [f"fabricated:{kind}:{v}" for v in sorted(found - allowed)]
        if not rule.get("keep", True):
            continue
        required = _values(pattern, source)
        # core 가 넘긴 값도 확인하되, 무시하기로 한 원문 조각에서 나온 값은 뺀다
        required |= {
            squash(s["value"]) for e in evidence for s in e.get("slots", [])
            if s.get("type") == kind and squash(s["value"]) in squash(source)
        }
        for value in sorted(required):
            if value not in found and not any(squash(w) in flat for w in synonyms.get(value, [])):
                missing.append(f"slot:{kind}:{value}")

    for rule in config.get("polarity", []):
        if any(squash(w) in squash(source) for w in rule["source"]) and not any(squash(w) in flat for w in rule["answer"]):
            missing.append(f"polarity:{rule['name']}")
    missing += [f"forbidden:{p}" for p in config.get("forbidden", []) if re.search(p, body)]

    if config.get("subject_roles"):
        missing += subject_mismatches(source, body, config["subject_roles"], config.get("subject_optional", ()))
    missing += boundary_mismatches(source, body, config.get("boundary_words", {}))

    cited = [int(n) for n in CITATION_RE.findall(text)]
    if config.get("require_citation", True) and not cited:
        missing.append("citation:none")
    missing += [f"citation:out_of_range:{n}" for n in sorted(set(cited)) if not 1 <= n <= len(documents(evidence))]

    ratio = copy_ratio(known, text, config.get("copy_ngram", 8))
    if ratio > config.get("copy_max", 0.65):
        missing.append(f"copy:{ratio:.2f}")
    return {"passed": not missing, "missing": missing, "copy_ratio": round(ratio, 4)}
