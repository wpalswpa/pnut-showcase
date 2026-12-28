"""② 기계 코어: 신호로 원문 문서를 찾고, 그 원문 문장에서 조건·예외 슬롯을 그대로 뽑는다. 글을 고쳐 쓰지 않는다.

앞선 실험(조건 앞말을 잘라 확인 질문을 만드는 방식)은 잘린 조각이 질문이 되어 쓸 수 없었다.
그래서 여기서는 문장을 자르거나 틀에 끼우지 않고, 슬롯이 든 문장 전체를 근거로 넘긴다. 묻는 말을 만드는 일은 ③ 의 몫이다.

E3 에서 더한 것(모두 어댑터 값으로만 움직이고, 어댑터의 modules 로 끌 수 있다):
  toc      제목(목차)만으로 후보 구역을 먼저 고르고 그 안에서 본문 검색
  version  질문의 연도로 판본 범위 밖 문서를 빼고, 시점이 없는데 판본이 갈리면 되묻는다
  negation 질문에서 빼 달라고 한 말이 제목에 든 문서를 뒤로 민다
  abstain  질문 조각을 첫 문서가 덮는 비율이 문턱 미만이면 문서를 내지 않는다
  split    같은 문서 안의 단서·예외 문장을 모두 모아 원칙과 나눠 낸다
  refs     근거 문장 속 참조 표지를 따라가 코퍼스의 문서를 붙인다
"""
from __future__ import annotations

import json
import math
import re
import urllib.request
from collections import Counter

from .adapter import Doc, DomainAdapter


def grams(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[가-힣]+|[A-Za-z]+|\d+", text.lower()):
        out += [w] if len(w) < 2 or not "가" <= w[0] <= "힣" else [w[i:i + 2] for i in range(len(w) - 1)]
    return out


def flat(text: str) -> str:
    return "".join(text.split())


class BM25:
    def __init__(self, texts: list[str], k1: float = 1.2, b: float = 0.75) -> None:
        self.post: dict[str, list[tuple[int, int]]] = {}
        lens = []
        for i, t in enumerate(texts):
            tf = Counter(grams(t))
            lens.append(sum(tf.values()))
            for g, n in tf.items():
                self.post.setdefault(g, []).append((i, n))
        avg = sum(lens) / max(len(lens), 1) or 1.0
        self.norm = [k1 * (1 - b + b * n / avg) for n in lens]
        self.k1, self.n = k1, len(texts)

    def scores(self, query: str) -> dict[int, float]:
        score: dict[int, float] = {}
        for g in set(grams(query)):
            rows = self.post.get(g, [])
            idf = math.log(1 + (self.n - len(rows) + 0.5) / (len(rows) + 0.5))
            for i, tf in rows:
                score[i] = score.get(i, 0.0) + idf * tf * (self.k1 + 1) / (tf + self.norm[i])
        return score

    def rank(self, query: str, k: int) -> list[int]:
        score = self.scores(query)
        return sorted(score, key=lambda i: (-score[i], i))[:k]


def embed_ollama(model: str, texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), 32):
        req = urllib.request.Request("http://127.0.0.1:11434/api/embed", json.dumps({"model": model, "input": texts[i:i + 32], "truncate": True}).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            out += json.loads(r.read())["embeddings"]
    return [[x / (math.sqrt(sum(y * y for y in v)) or 1.0) for x in v] for v in out]


def rrf(lists: list[list[int]], k: int, c: int = 60) -> list[int]:
    s: dict[int, float] = {}
    for lst in lists:
        for r, i in enumerate(lst):
            s[i] = s.get(i, 0.0) + 1 / (c + r)
    return sorted(s, key=lambda i: (-s[i], i))[:k]


class Index:
    def __init__(self, adapter: DomainAdapter, docs: list[Doc], vectors=None, embed=None) -> None:
        """vectors 는 docs 순서의 단위 벡터(numpy 배열). embed(글 목록) 이 있으면 BM25 와 RRF 로 합친다."""
        self.a, self.docs, self.vectors, self.embed = adapter, docs, vectors, embed
        self.bm25 = BM25([f"{d.title} {d.title} {d.text}" for d in docs])
        self.titles = BM25([f"{d.group} {d.title}" for d in docs])
        self.by_title = {flat(d.title): i for i, d in enumerate(docs)}

    # ---------- 목차 ----------
    def toc(self) -> list[dict]:
        """문서 묶음과 제목. 본문은 넣지 않는다."""
        return [{"id": d.id, "group": d.group, "title": d.title} for d in self.docs]

    def toc_candidates(self, text: str, n: int) -> list[str]:
        """제목만으로 고른 목차 후보 n 개(인코더가 문서 용어를 고를 때 보는 목록)."""
        return [self.docs[i].title for i in self.titles.rank(text, n)]

    # ---------- 검색 ----------
    def _order(self, text: str, hybrid: bool, pool: int = 100) -> list[int]:
        cfg = self.a.toc
        if self.a.on("toc") and cfg.get("stage1_k"):
            cand = self.titles.rank(text, int(cfg["stage1_k"]))
            if cand:
                body = self.bm25.scores(text)
                order = sorted(cand, key=lambda i: (-body.get(i, 0.0), cand.index(i)))
                if hybrid:
                    sim = self.vectors[cand] @ self.embed([text])[0]
                    order = rrf([order, [cand[int(j)] for j in (-sim).argsort()]], pool)
                rest = [i for i in self.bm25.rank(text, pool) if i not in set(order)]  # 1단계 후보가 모자라면 본문 검색으로 채운다
                return (order + rest)[:pool]
        order = self.bm25.rank(text, pool)
        if hybrid:
            q = self.embed([text])[0]
            sim = self.vectors @ q
            order = rrf([order, [int(i) for i in (-sim).argsort()[:pool]]], pool)
        return order

    def search(self, text: str, k: int = 3, hybrid: bool = False) -> list[Doc]:
        """신호 없이 글만으로 찾는 길(E2 와 같은 부름꼴). 거절·판본·부정은 lookup 이 맡는다."""
        if not text.strip():
            return []
        return [self.docs[i] for i in self._order(text, hybrid)[:k]]

    def grounding(self, text: str, doc: Doc) -> float:
        """질문 조각 가운데 문서가 덮는 비율. 드문 조각일수록 무겁다(idf 가중)."""
        want = set(grams(text))
        if not want:
            return 0.0
        have = set(grams(f"{doc.title} {doc.text}"))
        total = sum(self.idf(g) for g in want)
        return sum(self.idf(g) for g in want & have) / total if total else 0.0

    def _years(self, signal: dict) -> list[int]:
        pat = self.a.version.get("query_year")
        if not pat:
            return []
        out = []
        for c in signal.get("constraints", []):
            out += [int(m.group(1)) for m in re.finditer(pat, c.get("surface", ""))]
        return out

    def lookup(self, signal: dict, k: int = 3, hybrid: bool = False) -> dict:
        """반환: {"docs": [Doc], "abstain_reason": str|None, "version_ask": {...}|None, "grounding": float|None}"""
        from .encoder import search_text
        text = search_text(signal)
        if not text.strip():
            return {"docs": [], "abstain_reason": "no_signal", "version_ask": None, "grounding": None}
        order = self._order(text, hybrid)
        docs = [self.docs[i] for i in order]
        version_ask = None
        if self.a.on("version") and self.a.version:
            years = self._years(signal)
            if years:
                y = years[0]
                keep = lambda d: (not d.effective_from or d.effective_from[:4] <= str(y)) and (not d.effective_to or d.effective_to[:4] >= str(y))  # noqa: E731
                docs = [d for d in docs if keep(d)]
            else:
                head = docs[:k]
                for d in head:
                    spans = {x.effective_from for x in self.docs if flat(x.title) == flat(d.title) and x.effective_from}
                    if len(spans) >= 2:
                        version_ask = {"slot": "version", "title": d.title, "options": sorted(spans)}
                        break
        negs = [flat(n["surface"]) for n in signal.get("negations", []) if n.get("surface")]
        if self.a.on("negation") and self.a.retrieval.get("negation_penalty") and negs:
            docs = [d for d in docs if not any(n in flat(d.title) for n in negs)] + [d for d in docs if any(n in flat(d.title) for n in negs)]
        docs = docs[:k]
        score = self.grounding(text, docs[0]) if docs else None
        cut = self.a.retrieval.get("abstain_threshold")
        if self.a.on("abstain") and cut is not None and (score is None or score < float(cut)):
            return {"docs": [], "abstain_reason": "low_grounding", "version_ask": None, "grounding": score}
        return {"docs": docs, "abstain_reason": None, "version_ask": version_ask, "grounding": score}

    # ---------- 근거 ----------
    def sentences(self, doc: Doc) -> list[str]:
        return [s.strip() for s in self.a.split.split(doc.text) if len(s.strip()) >= 8]

    def idf(self, gram: str) -> float:
        n = len(self.bm25.post.get(gram, []))
        return math.log(1 + (self.bm25.n - n + 0.5) / (n + 0.5))

    def slots(self, sent: str) -> list[dict]:
        return [{"type": s["type"], "value": m.group(0), "keep": s.get("keep", True), "rank": s.get("rank", True), "always": s.get("always", False)}
                for s in self.a.slots for m in re.finditer(s["pattern"], sent)]

    def _row(self, doc: Doc, sent: str, found: list[dict]) -> dict:
        return {"doc": doc.id, "title": doc.title, "sentence": sent, "slots": [{k: v for k, v in x.items() if k != "always"} for x in found]}

    def _picked(self, sents: list[str], found: list[list[dict]], text: str, seeds: int) -> list[int]:
        want = set(grams(text))
        score = [sum(self.idf(g) for g in want & set(grams(s))) / math.sqrt(1 + len(s) / 100) for s in sents]
        ranked = [any(x["rank"] for x in f) for f in found]
        picked = sorted((i for i in range(len(sents)) if score[i] > 0), key=lambda i: (-score[i], not ranked[i], i))[:seeds]
        return picked or [i for i in range(len(sents)) if ranked[i]][:1]

    def evidence(self, doc: Doc, text: str, limit: int = 4, seeds: int = 2) -> list[dict]:
        """질문의 드문 조각이 많이 겹치는 문장 seeds 개와, 그 바로 뒤에 이어지는 always 슬롯(예외 등) 문장만. 문장은 원문 그대로다.

        슬롯이 있다는 까닭만으로는 넣지 않는다(질문과 무관한 문장이 근거가 되면 ③ 이 빠뜨린 것처럼 보인다).
        겹치는 문장이 하나도 없으면 순위 슬롯이 있는 첫 문장 하나만 낸다.
        """
        sents = self.sentences(doc)
        found = [self.slots(s) for s in sents]
        out: list[int] = []
        for i in self._picked(sents, found, text, seeds):
            if i not in out and len(out) < limit:
                out.append(i)
            j = i + 1
            while j < len(sents) and len(out) < limit and any(x["always"] for x in found[j]):
                if j not in out:
                    out.append(j)
                j += 1
        return [self._row(doc, sents[i], found[i]) for i in sorted(out)]

    def evidence_split(self, doc: Doc, text: str, seeds: int = 2) -> dict:
        """{"principle": [...], "exceptions": [...]}. split 모듈이 켜져 있으면 같은 문서의 always 문장을 모두 exceptions 에 싣는다.
        꺼져 있으면 evidence() 결과를 always 슬롯 여부로만 나눈다(E2b 와 같은 문장)."""
        if not self.a.on("split"):
            rows = self.evidence(doc, text, seeds=seeds)
            always = {t["type"] for t in self.a.slots if t.get("always")}
            is_exc = lambda r: any(s["type"] in always for s in r["slots"])  # noqa: E731
            return {"principle": [r for r in rows if not is_exc(r)], "exceptions": [r for r in rows if is_exc(r)]}
        sents = self.sentences(doc)
        found = [self.slots(s) for s in sents]
        picked = self._picked(sents, found, text, seeds)
        principle = [i for i in picked if not any(x["always"] for x in found[i])] or picked[:1]
        cap = int(self.a.retrieval.get("exceptions_max", 8))
        exceptions = [i for i in range(len(sents)) if i not in principle and any(x["always"] for x in found[i])][:cap]
        return {"principle": [self._row(doc, sents[i], found[i]) for i in sorted(principle)],
                "exceptions": [self._row(doc, sents[i], found[i]) for i in exceptions]}

    def references(self, doc: Doc, rows: list[dict]) -> dict:
        """근거 문장 속 참조 표지 → {"attached": [Doc], "unresolved": [표지]}. 자기 자신은 붙이지 않는다."""
        cfg = self.a.refs
        if not (self.a.on("refs") and cfg.get("pattern")):
            return {"attached": [], "unresolved": []}
        attached, unresolved, seen = [], [], set()
        for row in rows:
            for m in re.finditer(cfg["pattern"], row["sentence"]):
                fill = {"group": m.groupdict().get("group") or doc.group}
                target = cfg.get("target", "{0}").format(m.group(0), *m.groups(), **fill)
                key = flat(target)
                if key in seen:
                    continue
                seen.add(key)
                hit = next((d for t, i in self.by_title.items() if t.startswith(key) and (len(t) == len(key) or t[len(key)] not in "의0123456789")
                            for d in [self.docs[i]]), None)
                if hit is not None and hit.id != doc.id:
                    attached.append(hit)
                elif hit is None:
                    unresolved.append(m.group(0))
        return {"attached": attached, "unresolved": unresolved}

    def glossary(self) -> list[dict]:
        """코퍼스 안의 정의 문장에서 뽑은 용어 풀이 + 어댑터의 entries. 정의 문장은 원문 그대로다."""
        if hasattr(self, "_glossary"):
            return self._glossary
        cfg, out = self.a.glossary, []
        rule = cfg.get("from_corpus", {})
        if rule.get("title") and rule.get("term"):
            for d in self.docs:
                if re.search(rule["title"], flat(d.title)):
                    for s in self.sentences(d):
                        for m in re.finditer(rule["term"], s):
                            out.append({"term": m.group("term"), "definition": s, "doc": d.id, "title": d.title, "status": cfg.get("status", "draft")})
        out += [{**e, "status": e.get("status", cfg.get("status", "draft"))} for e in cfg.get("entries", [])]
        self._glossary = out
        return out
