"""E3 법령 평가 문항 만들기. 구현 코드보다 먼저 한 번 돌려 결과를 고정한다(결과를 보고 규칙을 바꾸지 않는다).

입력
- --texts: 생활법령정보(법제처) «이슈 Q&A» PDF 에서 뽑은 글(JSON, {자료 번호: 글}). 이미 받아 둔 파일만 읽는다.
- --laws-dir: 답변이 조 번호와 함께 인용한 법령의 원문(legalize-kr, 원 출처 law.go.kr). 파일 이름은 띄어쓰기를 뺀 법령 이름 + .md.

정하는 것
- 한 묶음은 «Q / A» 표지 뒤의 질문(첫 물음표까지)과 그 뒤의 답이다.
- 코퍼스: 받은 법령 가운데 sha256(이름) 첫 바이트가 짝수인 것. 홀수인 것과 받지 못한 것(고시·규정 등)은 코퍼스 밖이다.
- 정답: 답이 인용한 「법명」 제N조(의M) 가운데 코퍼스 안 법령의 조. 하나라도 있으면 범위 안(in).
  조 번호와 함께 인용한 법령이 모두 코퍼스 밖이면 범위 밖(out). 조 번호 인용이 없으면 버린다.
- 나누기: id 의 sha256 순서로 앞 1/3 은 dev, 나머지는 test.

    python -m mlops.coreshell.eval.build_law_eval --texts T.json --laws-dir DIR --private Q.jsonl --public mlops/coreshell/eval/law_easylaw_v1.json

--private 에는 질문 원문과 정답 정규식이 들어가므로 Git 밖에 둔다. --public 에는 id·질문 해시·정답 조·범위·묶음과 코퍼스 목록만 쓴다.
화면에는 건수만 찍는다(만드는 사람도 질문을 읽지 않는다).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

BLOCK = re.compile(r"\nQ\s*\nA\s*\n")
CITE = re.compile(r"「([^」]+)」\s*([^「」()（）]*)")
ARTICLE = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
PAGE = re.compile(r"\n\s*\d+\s*\|\s*\d+\s*\n.*Q&A\s*\n")


def norm(name: str) -> str:
    return "".join(name.split())


def in_corpus(name: str) -> bool:
    return hashlib.sha256(name.encode()).digest()[0] % 2 == 0


def blocks(text: str) -> list[tuple[str, str]]:
    parts = BLOCK.split(PAGE.sub("\n", text))
    out = []
    for part in parts[1:]:
        q, _, rest = part.partition("?")
        if rest and len(q) <= 400:
            out.append((" ".join(q.split()) + "?", rest))
    return out


def citations(answer: str) -> list[tuple[str, str]]:
    """(띄어쓰기 뺀 법령 이름, 조 표기) 목록. 조 번호가 없는 인용은 뺀다."""
    out = []
    for name, tail in CITE.findall(" ".join(answer.split())):
        for n, sub in ARTICLE.findall(tail):
            out.append((norm(name), f"제{n}조" + (f"의{sub}" if sub else "")))
    return list(dict.fromkeys(out))


def gold_pattern(law: str, article: str) -> str:
    """run_eval.hit 는 문서 제목에서 띄어쓰기를 뺀 글에 re.search 한다. 제목은 «법령 제N조 (제목)»."""
    return "^" + re.escape(law + article) + ("(?!의)" if "의" not in article else "") + r"(?:\(|$)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--texts", type=Path, required=True)
    ap.add_argument("--laws-dir", type=Path, required=True)
    ap.add_argument("--private", type=Path, required=True)
    ap.add_argument("--public", type=Path, required=True)
    a = ap.parse_args()
    have = {p.stem for p in a.laws_dir.glob("*.md")}
    corpus = sorted(n for n in have if in_corpus(n))
    texts = json.loads(a.texts.read_text(encoding="utf-8"))
    rows, count = [], Counter()
    for key in sorted(texts, key=lambda k: int(k) if k.isdigit() else k):
        for i, (q, ans) in enumerate(blocks(texts[key])):
            cites = citations(ans)
            if not cites:
                count["no_article_citation"] += 1
                continue
            gold = [f"{law} {art}" for law, art in cites if law in corpus]
            rows.append({"id": f"easylaw{key}-{i}", "query": q, "scope": "in" if gold else "out", "gold_articles": gold,
                         "gold": [gold_pattern(*g.split(" ", 1)) for g in gold]})
    rows.sort(key=lambda r: hashlib.sha256(r["id"].encode()).hexdigest())
    cut = len(rows) // 3
    for j, r in enumerate(rows):
        r["set"] = "dev" if j < cut else "test"
        count[f"{r['set']}_{r['scope']}"] += 1
    a.private.parent.mkdir(parents=True, exist_ok=True)
    a.private.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    public = {"source": "생활법령정보 이슈 Q&A(법제처, easylaw.go.kr) 답변의 조문 인용", "corpus_rule": "받은 법령 중 sha256(이름) 첫 바이트 짝수",
              "corpus": corpus, "outside_fetched": sorted(have - set(corpus)),
              "rows": [{"id": r["id"], "query_sha256": hashlib.sha256(r["query"].encode()).hexdigest()[:16], "scope": r["scope"], "set": r["set"],
                        "gold_articles": r["gold_articles"]} for r in rows]}
    a.public.write_text(json.dumps(public, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({"rows": len(rows), "corpus_laws": len(corpus), **count}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
