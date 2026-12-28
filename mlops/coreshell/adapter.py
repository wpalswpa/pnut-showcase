"""DomainAdapter: 도메인마다 달라지는 값은 모두 JSON 어댑터에서 읽는다. 이 패키지의 코드에는 도메인 낱말을 쓰지 않는다."""
from __future__ import annotations

import gzip
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

REQUIRED = ("name", "description", "corpus", "intents", "sentence_split", "slots", "encoder", "gate")


MODULES = ("toc", "version", "split", "negation", "abstain", "refs")


@dataclass(frozen=True)
class Doc:
    id: str
    title: str
    text: str
    group: str = ""            # 목차의 윗 묶음(파일 이름, jsonl 의 첫 group_by 값)
    effective_from: str = ""   # 판본 시작(YYYY-MM-DD). 모르면 빈 값
    effective_to: str = ""


@dataclass(frozen=True)
class DomainAdapter:
    name: str
    description: str
    intents: tuple[str, ...]
    split: re.Pattern[str]
    slots: tuple[dict, ...]        # {type, pattern, keep, always?, synonyms?}. core 와 gate 가 같은 것을 읽는다
    encoder: dict
    retrieval: dict
    gate: dict
    corpus: dict
    base: Path
    decoder: dict
    toc: dict = field(default_factory=dict)
    version: dict = field(default_factory=dict)
    refs: dict = field(default_factory=dict)
    templates: dict = field(default_factory=dict)
    glossary: dict = field(default_factory=dict)
    modules: dict = field(default_factory=dict)

    def on(self, name: str) -> bool:
        """모듈 스위치. 어댑터에 값이 없으면 켠다(절제 실험은 modules 로 끈다)."""
        return bool(self.modules.get(name, True))


def load_adapter(path: str | Path) -> DomainAdapter:
    path = Path(path)
    d = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in REQUIRED if k not in d]
    if missing:
        raise ValueError(f"{path.name}: {missing} 없음")
    for s in d["slots"]:
        re.compile(s["pattern"])  # 틀린 정규식은 읽을 때 멈춘다
    for key in ("pattern",):
        if d.get("refs", {}).get(key):
            re.compile(d["refs"][key])
    unknown = set(d.get("modules", {})) - set(MODULES)
    if unknown:
        raise ValueError(f"{path.name}: 모르는 모듈 {sorted(unknown)}")
    slots = tuple(d["slots"])
    return DomainAdapter(d["name"], d["description"], tuple(d["intents"]), re.compile(d["sentence_split"]), slots,
                         d["encoder"], d.get("retrieval", {}), d["gate"], d["corpus"], path.resolve().parent, d.get("decoder", {}),
                         d.get("toc", {}), d.get("version", {}), d.get("refs", {}), d.get("templates", {}), d.get("glossary", {}),
                         d.get("modules", {}))


def _resolve(a: DomainAdapter, p: str) -> Path:
    s = os.path.expandvars(os.path.expanduser(p))
    if "$" in s:
        raise ValueError(f"환경변수가 없다: {p}")
    return Path(s) if Path(s).is_absolute() else a.base / s


def load_corpus(a: DomainAdapter) -> list[Doc]:
    """format=jsonl 은 group_by 칸이 같은 줄을 한 문서로 잇고, format=markdown 은 제목 줄(heading)마다 한 문서다."""
    c, v = a.corpus, a.version
    if c["format"] == "markdown":
        head, out = re.compile(c["heading"]), []
        for item in c["files"]:
            lines = _resolve(a, item["path"]).read_text(encoding="utf-8").splitlines()
            meta = _front_matter(lines)
            start, end = meta.get(v.get("from", ""), ""), meta.get(v.get("to", ""), "")
            title, body = None, []
            for line in [*lines, c.get("stop", "## ")]:
                m = head.match(line)
                if m or (c.get("stop") and line.startswith(c["stop"])):
                    if title and "".join(body).strip():
                        out.append(Doc(f"{item['name']} {title}", f"{item['name']} {title}", "\n".join(body).strip(), item["name"], start, end))
                    title, body = (line[m.end():].strip() if m else None), []
                elif title:
                    body.append(re.sub(r"\*\*", "", line))
        return out
    path = _resolve(a, c["path"])
    op = gzip.open if path.suffix == ".gz" else open
    groups: dict[tuple, list[str]] = {}
    spans: dict[tuple, tuple[str, str]] = {}
    with op(path, "rt", encoding="utf-8") as f:
        for row in map(json.loads, f):
            if all(row.get(k) in want for k, want in c.get("where", {}).items()):
                key = tuple(str(row[k]) for k in c["group_by"])
                groups.setdefault(key, []).append(row[c["text"]])
                spans.setdefault(key, (str(row.get(v.get("from", ""), "") or ""), str(row.get(v.get("to", ""), "") or "")))
    return [Doc("|".join(k), k[c["group_by"].index(c["title"])], "\n".join(t)[: c.get("max_chars", 6000)], k[0], *spans[k]) for k, t in groups.items()]


def _front_matter(lines: list[str]) -> dict[str, str]:
    """파일 맨 앞 «---» 사이의 «이름: 값» 줄. 따옴표는 벗긴다."""
    if not lines or lines[0].strip() != "---":
        return {}
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        k, sep, val = line.partition(":")
        if sep and not line.startswith((" ", "-")):
            out[k.strip()] = val.strip().strip("'\"")
    return out
