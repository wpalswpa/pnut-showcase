"""① 인코더: 일상어 질문 → 규격 신호 {intent, entities, constraints, negations, abstain}. 답하거나 판단하지 않는다."""
from __future__ import annotations

import json
import re
import urllib.request

from .adapter import DomainAdapter

SYSTEM = """너는 인코더다. 사람이 일상어로 쓴 질문을 검색 기계가 읽을 신호 JSON 으로만 바꾼다. 답하거나 판단하지 않는다.
분야: {description}
{{"intent": "{intents} 중 하나 또는 unknown", "entities": [{{"surface": "질문에 있는 말", "standard": "그 말을 이 분야 문서에서 쓰는 용어"}}], "constraints": [{{"surface": "질문에 있는 시점·기간·수량 조건"}}], "negations": [{{"surface": "하지 않았다고 했거나 빼 달라고 한 말"}}], "abstain": false}}
질문에 없는 일을 지어내지 않는다. 분야와 무관한 질문이면 abstain 을 true 로 한다."""

TOC_HINT = """standard 는 아래 «문서 목차»에 실제로 있는 말 가운데서만 고른다. 목차에 없으면 빈 값으로 둔다.
문서 목차:
{titles}"""


def slot_guide(a: DomainAdapter) -> str:
    """칸 정의서(SGD 방식): 어댑터의 칸 설명과 예시를 인코더 설명에 붙인다."""
    rows = []
    for s in a.slots:
        if s.get("description"):
            ex = "; ".join(s.get("examples", [])[:2])
            rows.append(f"- {s['type']}: {s['description']}" + (f" (예: {ex})" if ex else ""))
    return "칸 설명:\n" + "\n".join(rows) if rows else ""


def ollama(model: str, system: str, prompt: str, *, json_mode: bool = True, timeout: int = 600) -> str:
    body = {"model": model, "system": system, "prompt": prompt, "stream": False, "options": {"temperature": 0, "seed": 1, "num_predict": 700}}
    if json_mode:
        body["format"] = "json"
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["response"]


def missing_slots(query: str, a: DomainAdapter) -> list[str]:
    """되물을 수 있는 슬롯(ask) 가운데 질문에 값이 없는 종류. 모델에 맡기지 않고 어댑터의 정규식으로 본다."""
    return [s["type"] for s in a.slots if s.get("ask") and not re.search(s["pattern"], query)]


def _signal(query: str, a: DomainAdapter, intent: str, entities: list, constraints: list, negations: list, abstain: bool) -> dict:
    return {"intent": intent, "entities": entities, "constraints": constraints, "negations": negations,
            "missing_slots": missing_slots(query, a), "abstain": abstain or not entities}


def rule_constraints(query: str, a: DomainAdapter) -> list[dict]:
    """어댑터 encoder.constraint 정규식에 맞는 조각(시점·기간·수량). 없으면 빈 목록."""
    pat = a.encoder.get("constraint")
    return [{"surface": m.group(0)} for m in re.finditer(pat, query)] if pat else []


def encode_rules(query: str, a: DomainAdapter) -> dict:
    """모델 없는 기준선. 부정 표지 바로 앞 낱말은 negations, 나머지 낱말은 entities."""
    neg = re.compile(a.encoder["negation"])
    drop, particle = set(a.encoder.get("filler", [])), re.compile(a.encoder["particle"])
    ents, negs, prev = [], [], None
    for w in re.findall(r"[가-힣A-Za-z0-9]+", query):
        if neg.fullmatch(w):
            if prev:
                ents = [e for e in ents if e["surface"] != prev]
                negs.append({"surface": prev})
            prev = None
            continue
        base = particle.sub("", w)
        base = base if len(base) >= 2 else w
        if len(base) >= 2 and base not in drop:
            ents.append({"surface": base, "standard": ""})
            prev = base
    return _signal(query, a, "unknown", ents, rule_constraints(query, a), negs, False)


def parse_signal(raw: str, query: str, a: DomainAdapter, titles: list[str] | None = None) -> dict | None:
    """모델 출력을 규격에 맞춘다. surface 가 질문에 없는 항목은 버린다. 읽지 못하면 None.
    titles 가 있으면 standard 는 그 목차 제목에 실제로 든 말만 남긴다(외워 쓴 용어를 버린다)."""
    try:
        d = json.loads(raw)
        flat = "".join(query.split())

        def rows(key: str) -> list[dict]:
            out = []
            for x in d.get(key) or []:
                x = x if isinstance(x, dict) else {"surface": str(x)}
                s = str(x.get("surface", "")).strip()
                if s and "".join(s.split()) in flat:
                    out.append({"surface": s, "standard": str(x.get("standard", "")).strip()})
            return out
        intent = d.get("intent") if d.get("intent") in a.intents else "unknown"
        negs = rows("negations")
        ents = [e for e in rows("entities") if e["surface"] not in {n["surface"] for n in negs}]
        if titles is not None:
            pool = "".join("".join(t.split()) for t in titles)
            ents = [{**e, "standard": e["standard"] if "".join(e["standard"].split()) in pool else ""} for e in ents]
        return _signal(query, a, intent, ents, rows("constraints"), negs, bool(d.get("abstain")))
    except (ValueError, AttributeError, TypeError):
        return None


def encode_llm(query: str, a: DomainAdapter, model: str, generate=ollama, titles: list[str] | None = None) -> dict:
    """읽지 못한 출력은 규칙 인코더로 대신하고 fallback 에 표시한다. titles(목차 후보)를 주면 문서 용어를 그 안에서만 고른다."""
    system = SYSTEM.format(description=a.description, intents=", ".join(a.intents))
    guide = slot_guide(a)
    system += ("\n" + guide if guide else "") + ("\n" + TOC_HINT.format(titles="\n".join(titles)) if titles else "")
    got = parse_signal(generate(model, system, query), query, a, titles)
    return got if got is not None else {**encode_rules(query, a), "fallback": True}


def search_text(signal: dict) -> str:
    return " ".join(t for e in signal["entities"] for t in (e["surface"], e.get("standard", "")) if t)
