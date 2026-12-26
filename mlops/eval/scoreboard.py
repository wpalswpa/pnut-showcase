#!/usr/bin/env python3
"""점수판: 서비스 엔진을 모든 평가 묶음으로 한 번에 재고 표 하나로 낸다. 약관 DB 는 읽기 전용, 질문 기록은 남기지 않는다.

    PY=~/pnut-eval/.venv/bin/python
    $PY mlops/eval/scoreboard.py run --code <고친 폴더> --out after.json              고치는 동안: dev 만 잰다
    $PY mlops/eval/scoreboard.py run --code <고친 폴더> --out after.json --final      마지막 판정: test 도 잰다(실행 기록이 남는다)
    $PY mlops/eval/scoreboard.py table before.json after.json [--live 전.json 후.json]  전후 표(마크다운)
엔진은 --code 폴더의 backend 를, 문항과 채점 기준은 늘 이 파일이 있는 폴더 것을 쓴다. 기준 파일이 scoreboard_ruler_v1.json 과 다르면 멈춘다.
test 문항의 맞고 틀림은 화면과 결과 파일에 내지 않고 <out>.sealed.json 에 따로 둔다. 고치는 창은 이 파일을 열지 않는다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RULER = HERE / "scoreboard_ruler_v1.json"
FILES = ("mlops/eval/risk_eval_v1.json", "mlops/eval/risk_holdout_v1.json", "mlops/eval/fallback_eval_v1.json",
         "mlops/eval/unseen_faq_v1.json", "mlops/eval/unseen_split_v1.json", "mlops/faq/unseen_names.json")
LOCAL = Path.home() / "pnut/.runtime"
ITEMS = LOCAL / "wt-unseen/.runtime/unseen/items.jsonl"
ENV_FILE = Path.home() / "pnut-eval/.env"
FINAL_LOG = LOCAL / "score/final_runs.jsonl"
QUIET = (dt.time(1, 30), dt.time(7, 0))         # 야간 수집이 같은 DB 를 쓴다
# 1차 범위 밖 담보(ARCHITECTURE 2.20). 148문항 가운데 정답에 이 담보가 든 문항은 «실손(참고)» 로 따로 세고 나머지는 «정액담보» 다
OUT_OF_SCOPE = ("실손의료비",)
SCOPE_SETS = ("148 dev 정액담보", "148 dev 실손(참고)", "148 test 정액담보", "148 test 실손(참고)", "148 정액담보(dev+test)", "148 실손(참고, dev+test)")
TEST_SETS = ("148 test", "148 test 일상어", "148 test 정액담보", "148 test 실손(참고)", "148 정액담보(dev+test)", "148 실손(참고, dev+test)")
ORDER = ("60문항", "120문항", "148 dev", "148 dev 일상어", "148 dev 정액담보", "148 dev 실손(참고)",
         "148 test", "148 test 일상어", "148 test 정액담보", "148 test 실손(참고)", "148 정액담보(dev+test)", "148 실손(참고, dev+test)",
         "일상어 40", "무관 20", "무관 20(일상어 묶음)")
TRIES = 3


def js(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8"))


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def make_ruler(commit: str) -> dict:
    """채점 기준을 얼린다. 담보 규칙과 상황 사전은 고치는 대상이라, 정답 쪽은 이 시점 것을 따로 떠 둔다."""
    scen = {s["id"]: s["hidden_families"] for s in js(ROOT / "backend/data/scenario_expansions.json")}
    return {"version": "scoreboard_ruler_v1", "from_commit": commit, "files": {f: sha(ROOT / f) for f in FILES},
            "patterns": {f: r["patterns"] for f, r in js(ROOT / "backend/data/coverage_rules.json")["families"].items()},
            "everyday40": {q["id"]: sorted({f for e in q["expected"] for f in scen.get(e, [])})
                           for q in js(HERE / "fallback_eval_v1.json")["questions"] if q["expected"]}}


def check_ruler(ruler: dict) -> None:
    bad = [f for f, h in ruler["files"].items() if sha(ROOT / f) != h]
    if bad:
        raise SystemExit(f"평가 파일이 점수판 기준과 다르다. 되돌린 뒤 다시 잰다: {bad}")


def freeze_names(ruler: dict) -> None:
    """특약 이름 → 담보 라벨 표를 얼린 규칙으로 바꾼다(unseen.names 와 같은 방식)."""
    import unseen
    cfg, sq = unseen.config(), unseen.squash
    table = {sq(p): f for f, ps in ruler["patterns"].items() for p in ps if p not in cfg["skip"]}
    for src in (cfg["alias"], cfg["any_words"]):
        table |= {sq(w): f for f, ws in src.items() for w in ws}
    frozen = (sorted(table.items(), key=lambda x: -len(x[0])), {f: [f] for f in ruler["patterns"]} | cfg["any"], [], None)
    unseen.names = lambda: frozen


def load_sets(items: Path, final: bool) -> list[tuple[str, dict]]:
    """(묶음, 문항). 148문항의 질문 글은 저장소에 없어 items.jsonl 에서 읽는다."""
    split = js(HERE / "unseen_split_v1.json")
    hold, fb = js(HERE / "risk_holdout_v1.json"), js(HERE / "fallback_eval_v1.json")["questions"]
    out = [("60문항", q) for q in hold["questions"]] + [("120문항", q) for q in js(HERE / "risk_eval_v1.json")["questions"]]
    out += [("일상어 40", q) for q in fb if q["expected"]] + [("무관 20(일상어 묶음)", q) for q in fb if not q["expected"]]
    out += [("무관 20", q) for q in hold["irrelevant"]]
    by = {i["id"]: i for i in map(json.loads, items.open(encoding="utf-8"))}
    lab = {q["id"]: q for q in js(HERE / "unseen_faq_v1.json")["questions"]}
    for side in ("dev", "test") if final else ("dev",):
        out += [(f"148 {side}", {**lab[i], "query": by[i]["question"]}) for i in split[side]]
    return out


class Missed(logging.Handler):
    """엔진은 면책 조항을 못 읽어도 경고만 남기고 답한다. 그대로 두면 DB 장애가 «면책 누락» 으로 세어진다."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen: set[int] = set()

    def emit(self, rec: logging.LogRecord) -> None:
        if "면책 조항 조회 실패" in rec.getMessage():
            self.seen.add(threading.get_ident())


def ask(engine: Any, query: str, missed: Missed) -> dict:
    why = ""
    for n in range(TRIES):
        missed.seen.discard(threading.get_ident())
        try:
            r = engine.ask(query, record=False)
            if threading.get_ident() not in missed.seen:
                return r
            why = "면책 조항 조회 실패"
        except Exception as exc:  # noqa: BLE001 — 잠깐의 DB 오류는 다시 묻고, 끝까지 안 되면 실패로 적는다
            why = type(exc).__name__
        time.sleep(1 + 3 * n)
    raise RuntimeError(why)


def score(name: str, q: dict, r: dict, spec: dict, ruler: dict) -> dict:
    """문항 하나의 결과. 60·120 은 run_service_eval, 148 은 unseen_eval 의 규칙을 그대로 쓴다."""
    cards = r["hidden_riders"]
    row = {"set": name, "id": q["id"], "answered": bool(r["found"]), "abstained": bool(r["trace"].get("abstained")),
           "ms": round(r["trace"]["total_latency_ms"]), "cards": [c["coverage"] for c in cards[:3]]}
    if name in ("60문항", "120문항"):
        from run_service_eval import judge
        j = judge(q, spec["topics"][q["topic"]], r, [])
        return row | {"top1": j["top1"], "top3": j["top3"], "trap": q["trap"], "miss": j["excl_miss"], "critical": j["critical"]}
    if name.startswith("148"):
        from unseen_eval import judge as judge_unseen
        shown = [{"rider": c["rider_name"], "coverage": c["coverage"], "text": " ".join([c["clause"], *[x["clause"] for x in c.get("exclusion_clauses", [])]])} for c in cards[:3]]
        j = judge_unseen(q, shown, spec["topics"])
        return row | {"answered": j["answered"], "top1": j["top1"], "top3": j["top3"], "trap": q["trap"], "miss": j["miss"]}
    if name == "일상어 40":
        hit = [c in ruler["everyday40"][q["id"]] for c in row["cards"]]
        return row | {"top1": any(hit[:1]), "top3": any(hit)}
    return row


def git(code: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(code), *args], capture_output=True, text=True).stdout.strip()


def quiet(now: dt.time) -> bool:
    return QUIET[0] <= now < QUIET[1]


def run(a: argparse.Namespace) -> int:
    ruler = js(RULER)
    check_ruler(ruler)
    if quiet(dt.datetime.now().time()):
        raise SystemExit("01:30~07:00 에는 재지 않는다. 야간 수집이 같은 DB 를 쓴다")
    if not os.environ.get("TERMS_DB_URL"):
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []:
            k, _, v = line.partition("=")
            if k.strip() in ("TERMS_DB_URL", "PNUT_PG_CONNECT_TIMEOUT", "PNUT_PG_STATEMENT_MS"):
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
    code = a.code.resolve()
    sys.path[:0] = [str(code / "backend")]
    import shellcore.engine as eng      # 채점 코드보다 먼저 읽어야 --code 의 엔진이 쓰인다
    assert Path(eng.__file__).resolve().is_relative_to(code), f"다른 엔진을 읽었다: {eng.__file__}"
    sys.path[:0] = [str(HERE), str(ROOT / "mlops/faq"), str(ROOT / "mlops/retrieval")]
    freeze_names(ruler)
    spec, todo, missed, t0 = js(HERE / "risk_eval_v1.json"), load_sets(a.items, a.final), Missed(), time.time()
    logging.getLogger().addHandler(missed)
    engines = [eng.ShellCoreEngine() for _ in range(a.workers)]
    engines[0].catalog()
    for e in engines[1:]:
        e._catalog, e._catalog_at = engines[0]._catalog, engines[0]._catalog_at

    def part(k: int) -> list[dict]:
        out = []
        for name, q in todo[k::a.workers]:
            try:
                out.append(score(name, q, ask(engines[k], q["query"], missed), spec, ruler))
            except RuntimeError as exc:
                out.append({"set": name, "id": q["id"], "error": str(exc)})
        return out
    with ThreadPoolExecutor(a.workers) as ex:
        rows = [x for p in ex.map(part, range(a.workers)) for x in p]
    everyday = set(js(HERE / "unseen_split_v1.json")["everyday"])
    rows += [{**r, "set": r["set"] + " 일상어"} for r in rows if r["set"].startswith("148") and r["id"] in everyday]
    rows += scope_rows(rows)
    rows.sort(key=lambda r: (ORDER.index(r["set"]), r["id"]))
    sealed = [r for r in rows if r["set"] in TEST_SETS]
    rep = {"at": dt.datetime.now().isoformat(timespec="seconds"), "ruler": sha(RULER), "commit": git(code, "rev-parse", "--short", "HEAD"),
           "dirty": sorted(x[3:] for x in git(code, "status", "--porcelain", "--", "backend").splitlines()), "backend": tree_hash(code / "backend"),
           "env": sorted(k for k in os.environ if k.startswith("PNUT_") and not k.startswith("PNUT_PG_")), "seconds": round(time.time() - t0),
           "errors": sum("error" in r for r in rows), "summary": {s: summarize([r for r in rows if r["set"] == s]) for s in ORDER if any(r["set"] == s for r in rows)},
           "rows": [r for r in rows if r["set"] not in TEST_SETS]}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if a.final:
        seal(a.out).write_text(json.dumps(sealed, ensure_ascii=False) + "\n", encoding="utf-8")
        FINAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with FINAL_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": rep["at"], "commit": rep["commit"], "dirty": bool(rep["dirty"]), "backend": rep["backend"], "code": str(code), "out": str(a.out.resolve())}, ensure_ascii=False) + "\n")
    print(table([rep], [rows], []))
    if rep["errors"]:
        print(f"\n**실패 {rep['errors']}건이 있어 판정에 쓰지 않는다. 다시 잰다.**")
        return 1
    return 0


def scope_rows(rows: list[dict]) -> list[dict]:
    """148문항을 정답 담보가 1차 범위 안(정액담보)인지 밖(실손, 참고)인지로 나눈 묶음. dev·test 가 다 있으면 합친 묶음도 낸다."""
    out = {q["id"] for q in js(HERE / "unseen_faq_v1.json")["questions"] if set(q["families"]) & set(OUT_OF_SCOPE)}
    base = [r for r in rows if r["set"] in ("148 dev", "148 test")]
    side = [{**r, "set": f"{r['set']} {'실손(참고)' if r['id'] in out else '정액담보'}"} for r in base]
    both = [{**r, "set": "148 실손(참고, dev+test)" if r["id"] in out else "148 정액담보(dev+test)"} for r in base]
    return side + (both if {r["set"] for r in base} == {"148 dev", "148 test"} else [])


def tree_hash(d: Path) -> str:
    """엔진 코드와 규칙 파일의 지문. 커밋하지 않은 고침도 가려낸다."""
    h = hashlib.sha256()
    for p in sorted([*d.glob("shellcore/**/*.py"), *d.glob("data/**/*.json")]):
        h.update(str(p.relative_to(d)).encode() + p.read_bytes())
    return h.hexdigest()[:12]


def seal(out: Path) -> Path:
    return out.with_suffix(".sealed.json")


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]
    s: dict[str, Any] = {"n": len(rows), "errors": len(rows) - len(ok), "answered": sum(r["answered"] for r in ok)}
    if ok and "top3" in ok[0]:
        s |= {"top1": sum(r["top1"] for r in ok), "top3": sum(r["top3"] for r in ok)}
    if ok and "miss" in ok[0]:
        s |= {"trap": sum(r["trap"] for r in ok), "miss": sum(r["miss"] for r in ok)}
    if ok and "critical" in ok[0]:
        s["critical"] = sum(r["critical"] for r in ok)
    if ok and "abstained" in ok[0]:
        s["abstained"] = sum(r["abstained"] for r in ok)
    ms = sorted(r["ms"] for r in ok)
    return s | ({"p50_ms": ms[len(ms) // 2], "p95_ms": ms[min(len(ms) - 1, int(len(ms) * .95))]} if ms else {})


def flips(a: list[dict], b: list[dict], key: str) -> tuple[int, int, float]:
    """(새로 참, 새로 거짓, 부호 검정 p). 두 쪽에 다 있는 문항만 견준다."""
    from math import comb
    x = {r["id"]: r[key] for r in a if key in r}
    up, down = (sum(r["id"] in x and bool(r[key]) is v and bool(x[r["id"]]) is not v for r in b if key in r) for v in (True, False))
    return up, down, min(1.0, 2 * sum(comb(up + down, k) for k in range(min(up, down) + 1)) / 2 ** (up + down))


def wilson(k: int, n: int) -> str:
    if not n:
        return "-"
    z, p = 1.96, k / n
    mid, half = p + z * z / 2 / n, z * ((p * (1 - p) + z * z / 4 / n) / n) ** .5
    return f"{100 * (mid - half) / (1 + z * z / n):.0f}~{100 * (mid + half) / (1 + z * z / n):.0f}%"


COLS = (("Top-1", "top1", "n"), ("Top-3", "top3", "n"), ("면책 누락", "miss", "trap"), ("치명 오류", "critical", "n"), ("답함", "answered", "n"), ("거절함", "abstained", "n"))


def table(reps: list[dict], rows: list[list[dict]], live: list[dict]) -> str:
    """전후가 있으면 «전 → 후», 하나면 값만. 문항 id 는 적지 않는다."""
    last = reps[-1]
    out = ["코드 " + " → ".join(f"`{r['commit']}{'+고침' if r['dirty'] else ''}`({r['backend']})" for r in reps) + f", 기준 `{last['ruler']}`", "",
           "| 묶음 | " + " | ".join(c for c, *_ in COLS) + " | Top-3 95% 구간 | " + ("Top-3 얻음/잃음(p) | 누락 늘어남/줄어듦(p) | " if len(reps) > 1 else "") + "p95 |",
           "|---" * (len(COLS) + 3 + 2 * (len(reps) > 1)) + "|"]
    for s in ORDER:
        if any(s not in r["summary"] for r in reps):
            continue
        ss, sets = [r["summary"][s] for r in reps], [[x for x in rr if x["set"] == s and "error" not in x] for rr in rows]
        cell = [f"{' → '.join(str(x[k]) for x in ss)}/{ss[-1][n]}" if all(k in x for x in ss) else "-" for _, k, n in COLS]
        cell.append(wilson(ss[-1]["top3"], ss[-1]["n"]) if "top3" in ss[-1] else "-")
        if len(reps) > 1:
            for k in ("top3", "miss"):
                cell.append("+{} / -{} ({:.2f})".format(*flips(*sets, k)) if k in ss[-1] else "-")
        cell.append(" → ".join(f"{x['p95_ms'] / 1000:.1f}s" for x in ss))
        out.append(f"| {s} | " + " | ".join(cell) + " |")
    if live:
        kinds = list(dict.fromkeys(k for x in live for k in x["defects"]))
        out += ["", "라이브 30문항(live_check): " + ", ".join(f"{k} {' → '.join(str(x['defects'].get(k, {}).get('k', 0)) for x in live)}/30" for k in kinds)]
    return "\n".join(out)


def live_summary(p: Path) -> dict:
    """live_check judge 결과. 보고서처럼 여러 판이 든 파일이면 «파일.json:live_v18» 로 고른다."""
    name, _, key = str(p).partition(".json:")
    d = js(Path(name + ".json") if key else p)
    return (d[key] if key else d)["summary"]


def show(a: argparse.Namespace) -> int:
    reps = [js(p) for p in a.runs]
    if len({r["ruler"] for r in reps}) > 1:
        raise SystemExit("두 결과의 채점 기준이 다르다. 같은 점수판으로 다시 잰다")
    if any(r["errors"] for r in reps):
        raise SystemExit("실패한 문항이 있는 결과다. 다시 잰다")
    rows = [r["rows"] + (js(seal(p)) if seal(p).exists() else []) for r, p in zip(reps, a.runs)]
    for rep, rr in zip(reps, rows):      # 묶음을 나누기 전에 잰 결과(v19 기준값 등)도 같은 묶음으로 본다
        if not any(x["set"] in SCOPE_SETS for x in rr):
            rr += scope_rows(rr)
        for s in SCOPE_SETS:
            if s not in rep["summary"] and any(x["set"] == s for x in rr):
                rep["summary"][s] = summarize([x for x in rr if x["set"] == s])
    print(table(reps, rows, [live_summary(p) for p in a.live]))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--code", type=Path, default=ROOT, help="잴 코드 폴더(안에 backend 가 있어야 한다)")
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--final", action="store_true", help="test 74문항도 잰다. 고침이 끝난 뒤 한 번만")
    r.add_argument("--items", type=Path, default=ITEMS)
    r.add_argument("--workers", type=int, default=3, choices=(1, 2, 3, 4), help="운영 DB 를 같이 쓰므로 올리지 않는다")
    t = sub.add_parser("table")
    t.add_argument("runs", type=Path, nargs="+")
    t.add_argument("--live", type=Path, nargs="*", default=[])
    f = sub.add_parser("freeze", help="채점 기준을 새로 뜬다(점수판 주인만)")
    f.add_argument("--commit", required=True)
    a = ap.parse_args()
    if a.cmd == "freeze":
        RULER.write_text(json.dumps(make_ruler(a.commit), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return 0
    return run(a) if a.cmd == "run" else show(a)


if __name__ == "__main__":
    raise SystemExit(main())
