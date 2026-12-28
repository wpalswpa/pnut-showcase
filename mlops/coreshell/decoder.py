"""③ 디코더.

E3 부터 서비스 경로(pipeline.run)는 render() 만 쓴다: 실행 중 LLM 을 부르지 않고, 고정 칸 6개에 어댑터의
templates 문장과 원문 인용, 코퍼스 정의 조항에서 뽑은 용어 풀이만 채운다(AP 실적 기사·SBC·Direct File 방식).
LLM 윤문(decode, decode_with_repair, decode_atomic)은 E2·I2 재현용으로만 남긴다. I2 실측(조항 통과 0~8/660)으로 서비스에서 기각했다.

아래는 E2 의 LLM 윤문 설명이다. 기계 코어가 확정한 원문 문장과 잠긴 슬롯만 받아 마지막에 한 번 쉬운 말로 옮긴다.

게이트에 걸리면 문제 목록을 돌려주고 한 번만 다시 쓴다(Self-Repair). 그래도 통과하지 못하면
passed=False 를 돌려주므로, 호출하는 쪽은 윤문 글 대신 원문 문장을 보여 줘야 한다.
재생성이 게이트 결과를 쓰기 때문에 게이트 통과율은 독립 평가 지표가 아니다.

어댑터에서 읽는 값:
  decoder: {"model", "url", "temperature", "max_tokens", "num_ctx",
            "instructions": [도메인별 추가 규칙], "replacements": {어려운 말: 쉬운 말}}
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from typing import Any, Callable

from .gate import CITATION_RE, check, documents, field, squash

Llm = Callable[[list[dict]], str]

RULES = (
    "원문 문장을 그대로 옮겨 적지 말고 짧은 문장으로 나눠 일상어로 새로 써라.",
    "잠긴 값은 하나도 빠뜨리거나 바꾸지 말고 그대로 써라.",
    "예외, 제외, 부정의 뜻을 반대로 바꾸지 마라.",
    "원문에 없는 내용이나 값을 만들지 말고 결과를 단정하지 마라.",
    "존댓말로 쓰고 모든 문장 끝에 근거 번호를 [1] 처럼 붙여라. 제목과 부연 설명은 쓰지 마라.",
)

PROBLEMS = {"slot": "빠진 값", "fabricated": "원문에 없는 값", "polarity": "뜻이 사라진 부정·예외",
            "forbidden": "쓰면 안 되는 표현", "subject": "누가·누구에게가 원문과 다름", "citation": "근거 번호 오류", "copy": "원문을 너무 많이 베낌(비율)"}


ATOMIC_RULES = (
    "원문 문장 하나를 쉬운 문장 하나로 옮겨라. 다른 문장과 합치거나 일부를 생략하지 마라.",
    "조건, 대상, 수치, 예외를 모두 남기고 누가 누구에게 하는지를 바꾸지 마라.",
    "어려운 말은 일상어로 바꾸고 원문을 그대로 옮겨 적지 마라.",
    RULES[1], RULES[2], RULES[3], RULES[4],
)


def build_prompt(query: str, evidence: list[dict], adapter: Any, base_rules: tuple = RULES) -> str:
    config = field(adapter, "decoder", {})
    docs = documents(evidence)
    facts = "\n".join(f"- [{docs.index(e.get('doc', '')) + 1}] {e.get('sentence', '')}" for e in evidence)
    locked = list(dict.fromkeys(s["value"] for e in evidence for s in e.get("slots", [])))
    rules = list(base_rules) + list(config.get("instructions", []))
    rules += [f"«{hard}» 은(는) «{easy}» 라고 써라." for hard, easy in config.get("replacements", {}).items()]
    return (
        "아래 «원문 근거»만 사용해 질문한 사람이 이해할 수 있게 설명하라.\n\n"
        f"[잠긴 값] {json.dumps(locked, ensure_ascii=False)}\n\n[규칙]\n"
        + "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1))
        + f"\n\n[질문] {query}\n\n[원문 근거]\n{facts}"
    )


def ollama(adapter: Any) -> Llm:
    config = field(adapter, "decoder", {})

    def call(messages: list[dict]) -> str:
        body = {
            "model": config.get("model", "gemma3:27b"), "messages": messages, "stream": False, "think": False,
            "options": {"temperature": config.get("temperature", 0.1), "num_predict": config.get("max_tokens", 800),
                        "num_ctx": config.get("num_ctx", 8192)},
        }
        url = config.get("url", "http://127.0.0.1:11434/api/chat")
        for attempt in range(4):
            time.sleep(20 * attempt)  # 모델을 올리는 중에는 빈 응답이 즉시 온다
            request = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=600) as response:
                text = json.loads(response.read())["message"]["content"].strip()
            if text:
                return text
        raise RuntimeError("LLM 이 빈 응답만 돌려줌")

    return call


def _tidy(text: str, evidence: list[dict]) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if len(documents(evidence)) != 1 or not text:
        return text
    # 문서가 하나면 번호는 [1] 뿐이다. 문장마다 [2], [3] 을 매기는 버릇을 바로잡는다
    text = CITATION_RE.sub("[1]", text)
    return text if "[1]" in text else f"{text} [1]"


def decode(query: str, evidence: list[dict], adapter: Any, feedback: dict | None = None, llm: Llm | None = None,
           rules: tuple = RULES) -> str:
    """윤문 글 한 편. feedback={"draft": 앞선 글, "missing": gate.check 의 missing} 이면 고쳐 쓴다."""
    if not evidence:
        return ""
    messages = [{"role": "user", "content": build_prompt(query, evidence, adapter, rules)}]
    if feedback:
        lines = []
        for item in feedback["missing"]:
            kind, _, detail = item.partition(":")
            lines.append(f"- {PROBLEMS.get(kind, kind)}: {detail}")
        messages += [
            {"role": "assistant", "content": feedback["draft"]},
            {"role": "user", "content": "방금 쓴 글에 다음 문제가 있다.\n" + "\n".join(lines)
             + "\n모두 고쳐 글 전체를 다시 써라. 설명 없이 글만 써라."},
        ]
    return _tidy((llm or ollama(adapter))(messages), evidence)


def decode_with_repair(query: str, evidence: list[dict], adapter: Any, llm: Llm | None = None, rules: tuple = RULES) -> dict:
    """1회 생성 → 게이트 → 걸리면 1회만 재생성. 문제가 더 적은 쪽을 고른다."""
    text = decode(query, evidence, adapter, llm=llm, rules=rules)
    result = check(evidence, text, adapter)
    first_missing, attempts = result["missing"], 1
    if evidence and not result["passed"]:
        attempts = 2
        retry = decode(query, evidence, adapter, feedback={"draft": text, "missing": first_missing}, llm=llm, rules=rules)
        retried = check(evidence, retry, adapter)
        if retry and len(retried["missing"]) < len(result["missing"]):
            text, result = retry, retried
    return {"text": text, **result, "attempts": attempts, "first_missing": first_missing}


def decode_atomic(query: str, evidence: list[dict], adapter: Any, llm: Llm | None = None) -> dict:
    """근거 문장마다 따로 쓰고 따로 게이트를 건다(문장 1 : 1). 끝까지 걸린 문장은 원문을 그대로 낸다.

    반환: {"text": 통과한 윤문 + 걸린 자리의 원문, "draft": 게이트와 상관없이 이은 윤문, "passed": 전 문장 통과 여부, "units": [...]}
    """
    docs = documents(evidence)
    shown, drafts, units = [], [], []
    for item in evidence:
        got = decode_with_repair(query, [item], adapter, llm=llm, rules=ATOMIC_RULES)
        number = f"[{docs.index(item.get('doc', '')) + 1}]"
        draft = CITATION_RE.sub(number, got["text"])
        drafts.append(draft)
        shown.append(draft if got["passed"] else f"{item.get('sentence', '')} {number}")
        units.append(got)
    return {"text": "\n".join(shown), "draft": "\n".join(drafts), "units": units,
            "passed": bool(units) and all(u["passed"] for u in units)}


def clarify(query: str, evidence: list[dict], adapter: Any, missing_slots: tuple[str, ...] | list[str] = ()) -> list[dict]:
    """답이 갈리는 지점을 되묻는다. LLM 을 쓰지 않고, 선택지는 원문에서 뽑힌 슬롯 값 그대로다.

    어댑터의 slots[] 에서 "ask": true 인 종류만 묻는다("label" 은 화면에 쓸 이름, "question" 은 선택).
    묻는 경우: 근거에 서로 다른 값이 둘 이상이고(원문 갈림), 질문에 그중 어느 값도 없을 때.
    missing_slots(① 이 비었다고 한 종류)는 먼저 묻는다. 값이 둘 미만이면 선택지를 지어내지 않고 건너뛴다.
    """
    flat = squash(query)
    out = []
    for rule in field(adapter, "slots", []):
        if not rule.get("ask"):
            continue
        options: dict[str, dict] = {}
        for item in evidence:
            for slot in item.get("slots", []):
                if slot["type"] == rule["type"]:
                    options.setdefault(squash(slot["value"]), {"value": slot["value"], "doc": item.get("doc", "")})
        if len(options) < 2 or any(value in flat for value in options):
            continue
        label = rule.get("label", rule["type"])
        question = rule.get("question", "«{label}» 에 따라 내용이 달라집니다. 어느 쪽인가요?")
        out.append({"slot": rule["type"], "question": question.replace("{label}", label), "options": list(options.values())})
    return sorted(out, key=lambda c: c["slot"] not in missing_slots)


# ---------------- E3: 실행 중 생성 없는 고정 칸 출력 ----------------

FIELDS = ("principle", "exceptions", "references", "clarify", "glossary", "sources")
DEFAULT_ITEM = {"principle": "{quote} [{n}]", "exceptions": "{quote} [{n}]", "references": "{doc}", "clarify": "{question}",
                "glossary": "{term}: {quote} [{doc}]", "sources": "[{n}] {doc}"}


def _tpl(adapter: Any, name: str) -> tuple[str, str, str]:
    t = field(adapter, "templates", {}).get(name, {})
    return t.get("label", name), t.get("text", DEFAULT_ITEM[name]), t.get("status", "draft")


def render(query: str, split: dict, adapter: Any, references: dict | None = None, asks: list[dict] | None = None,
           glossary: list[dict] | None = None) -> dict:
    """고정 칸 출력. 반환: {"fields": {칸: [줄]}, "text": 화면 글, "status": {칸: 승인 상태}, "gate": verify 결과}.

    원문 문장은 한 글자도 바꾸지 않고 {quote} 자리에 넣는다. 원문에 없는 조건은 어느 칸에도 만들지 않는다.
    용어 풀이는 인용 문장에 실제로 나온 용어만, 코퍼스의 정의 문장 그대로 싣는다.
    """
    split = unique(split)  # 같은 문장이 두 번 나오면 한 번만 싣는다(한 벌을 지워도 남은 벌 때문에 게이트가 못 잡는다)
    rows = split.get("principle", []) + split.get("exceptions", [])
    docs = documents(rows)
    num = lambda r: docs.index(r.get("doc", "")) + 1  # noqa: E731
    out: dict[str, list[str]] = {f: [] for f in FIELDS}
    for name in ("principle", "exceptions"):
        _, item, _ = _tpl(adapter, name)
        out[name] = [item.format(quote=r["sentence"], n=num(r), doc=r.get("title", "")) for r in split.get(name, [])]
    refs = references or {"attached": [], "unresolved": []}
    _, item, _ = _tpl(adapter, "references")
    out["references"] = [item.format(doc=d.title, quote="", n="") for d in refs["attached"]] + [item.format(doc=u, quote="", n="") for u in refs["unresolved"]]
    _, item, _ = _tpl(adapter, "clarify")
    out["clarify"] = [item.format(question=a["question"], options=", ".join(o["value"] for o in a.get("options", []))) for a in (asks or [])]
    quoted = squash(" ".join(r["sentence"] for r in rows))
    _, item, _ = _tpl(adapter, "glossary")
    seen: set[str] = set()
    for g in glossary or []:
        if squash(g["term"]) in quoted and g["term"] not in seen and len(seen) < 5:
            seen.add(g["term"])
            out["glossary"].append(item.format(term=g["term"], quote=g["definition"], doc=g.get("title", g.get("doc", ""))))
    _, item, _ = _tpl(adapter, "sources")
    titles = {r.get("doc", ""): r.get("title", "") for r in rows}
    out["sources"] = [item.format(n=i + 1, doc=titles.get(d, d), quote="") for i, d in enumerate(docs)]
    text = "\n".join(f"[{_tpl(adapter, f)[0]}]\n" + "\n".join(out[f]) for f in FIELDS if out[f])
    allowed = [g["definition"] for g in glossary or [] if g["term"] in seen]
    return {"fields": out, "text": text, "status": {f: _tpl(adapter, f)[2] for f in FIELDS}, "gate": verify(rows, text, adapter, allowed)}


def unique(split: dict) -> dict:
    """principle·exceptions 에서 같은 문장을 한 번만 남긴다(앞에 나온 칸이 갖는다)."""
    seen: set[str] = set()
    out = {}
    for name in ("principle", "exceptions"):
        out[name] = [r for r in split.get(name, []) if not (r["sentence"] in seen or seen.add(r["sentence"]))]
    return out


def verify(rows: list[dict], text: str, adapter: Any, allowed: list[str] | tuple = ()) -> dict:
    """결정론적 게이트. ① 근거 문장이 모두 한 글자도 바뀌지 않고 들어 있는가 ② 인용 밖 글에 원문에 없는 값·경계어·주체가 없는가.
    통과 못 하면 호출하는 쪽은 원문 문장만 보여 준다."""
    rows = list({r["sentence"]: r for r in rows}.values())
    missing, rest = [], text
    # 긴 문장부터 한 벌씩 지운다. 다른 인용 문장 속에 든 짧은 문장도 따로 한 벌이 있어야 한다
    for i, r in sorted(enumerate(rows), key=lambda x: -len(x[1]["sentence"])):
        if r["sentence"] in rest:
            rest = rest.replace(r["sentence"], " ", 1)
        else:
            missing.append(f"quote:{r.get('doc', '')}:{i}")
    for piece in allowed:
        rest = rest.replace(piece, " ")
    if rows:
        got = check(rows, rest + " [1]", {**_as_dict(adapter), "slots": [{**s, "keep": False} for s in field(adapter, "slots", [])],
                                          "gate": {**field(adapter, "gate", {}), "copy_max": 1.0, "polarity": [], "subject_roles": {}}})
        missing += [m for m in got["missing"] if m.startswith(("fabricated", "boundary", "forbidden"))]
    return {"passed": not missing, "missing": missing}


def _as_dict(adapter: Any) -> dict:
    return adapter if isinstance(adapter, dict) else {k: getattr(adapter, k) for k in ("slots", "gate", "decoder", "templates")}
