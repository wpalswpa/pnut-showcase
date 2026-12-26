"""champion 게이트 — 2026-12-21 확정 기준을 모두 넘은 판만 champion 이 된다. 기준은 고치지 않는다.

    python promote.py --card /build/out/card.json --p95-ms 42.1 --mem-mb 210 --image-tag v3 --git-sha abc1234

통과 → 판에 gate=passed · image_tag · git_sha · previous_champion 기록, 별칭 champion 이동, exit 0
탈락 → gate=rejected · 사유 기록, champion 그대로, exit 1 (파이프라인 정지 → 배포 없음)
같은 판(코드만 바뀐 경우) → 운영 기준(p95·메모리)만 다시 보고 image_tag 만 새 태그로 갱신
"""
import argparse
import json
import sys
from pathlib import Path

from mlflow import MlflowClient

from train import MODEL_NAME, require_tracking

GATE = {  # 확정값 — design/Mlops 실습 인프라.md §3.4, spec FR-009 + PR 2 일반화 게이트
    "top1_acc": 0.80,
    "top3_hit": 0.95,
    "wrong_top1": 0,
    "group_wrong_rate_max": 0.07,
    "abstain_rate_min": 0.80,
    "p95_ms": 150.0,
    "mem_mb": 1024.0,
    "model_mb": 50.0,  # 2026-12-23 추가(템플릿 5-3 크기 검사). 기준선 B0 는 run 의 baseline_top1 과 비교
}


def champion(client: MlflowClient):
    try:
        return client.get_model_version_by_alias(MODEL_NAME, "champion")
    except Exception:  # noqa: BLE001 — 첫 판이면 별칭이 없다
        return None


def judge(metrics: dict, p95_ms: float, mem_mb: float, champ_top1: float | None, new: bool = True) -> list[str]:
    """new=False 는 이미 champion 인 같은 판(코드만 바뀐 배포): B0·크기·일반화 지표가 없는 옛 run 도 운영 기준만 다시 본다."""
    reasons = []
    for key in ("baseline_top1", "model_mb", "group_wrong_rate", "abstain_rate"):
        if new and key not in metrics:
            reasons.append(f"{key} 기록 없음(옛 학습 코드의 run)")
    if "group_wrong_rate" in metrics and metrics["group_wrong_rate"] > GATE["group_wrong_rate_max"]:
        reasons.append(
            f"Group Split 치명 오류율 {metrics['group_wrong_rate']:.4f} > {GATE['group_wrong_rate_max']:.4f}"
        )
    if "abstain_rate" in metrics and metrics["abstain_rate"] < GATE["abstain_rate_min"]:
        reasons.append(
            f"무관 질문 거절률 {metrics['abstain_rate']:.4f} < {GATE['abstain_rate_min']:.4f}"
        )
    if "baseline_top1" in metrics and metrics["top1_acc"] <= metrics["baseline_top1"]:
        reasons.append(f"top1 {metrics['top1_acc']:.4f} <= 기준선 B0 {metrics['baseline_top1']:.4f}")
    if "model_mb" in metrics and metrics["model_mb"] > GATE["model_mb"]:
        reasons.append(f"모델 {metrics['model_mb']}MB > {GATE['model_mb']}MB")
    if metrics["top1_acc"] < GATE["top1_acc"]:
        reasons.append(f"top1 {metrics['top1_acc']:.4f} < {GATE['top1_acc']}")
    if metrics["top3_hit"] < GATE["top3_hit"]:
        reasons.append(f"top3 {metrics['top3_hit']:.4f} < {GATE['top3_hit']}")
    if metrics["wrong_top1"] > GATE["wrong_top1"]:
        reasons.append(f"엉뚱한 1위 {int(metrics['wrong_top1'])}건 > 0")
    if p95_ms > GATE["p95_ms"]:
        reasons.append(f"p95 {p95_ms}ms > {GATE['p95_ms']}ms")
    if mem_mb > GATE["mem_mb"]:
        reasons.append(f"메모리 {mem_mb}MB > {GATE['mem_mb']}MB")
    if champ_top1 is not None and metrics["top1_acc"] < champ_top1:
        reasons.append(f"top1 {metrics['top1_acc']:.4f} < champion {champ_top1:.4f}")
    return reasons


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--card", type=Path, default=Path("/build/out/card.json"))
    ap.add_argument("--p95-ms", type=float, required=True)
    ap.add_argument("--mem-mb", type=float, required=True)
    ap.add_argument("--image-tag", required=True)
    ap.add_argument("--git-sha", default="unknown")
    a = ap.parse_args()

    client = require_tracking()
    card = json.loads(a.card.read_text(encoding="utf-8"))
    ver = card["model_version"]
    run = client.get_run(card["run_id"])
    metrics = run.data.metrics
    old = champion(client)
    same = old is not None and str(old.version) == str(ver)
    champ_top1 = None
    if old is not None and not same:
        champ_top1 = client.get_run(old.run_id).data.metrics["top1_acc"]

    reasons = judge(metrics, a.p95_ms, a.mem_mb, champ_top1, new=not same)
    label = f"v{old.version}" if old else "없음"
    print(
        f"후보 v{ver} top1 {metrics['top1_acc']:.4f} top3 {metrics['top3_hit']:.4f} "
        f"wrong {int(metrics['wrong_top1'])} p95 {a.p95_ms}ms mem {a.mem_mb}MB  vs  champion {label}"
    )
    tag = lambda k, v: client.set_model_version_tag(MODEL_NAME, ver, k, str(v))  # noqa: E731
    tag("gate_p95_ms", a.p95_ms)
    tag("gate_mem_mb", a.mem_mb)
    if reasons:
        tag("gate", "rejected")
        tag("gate_reason", "; ".join(reasons))
        tag("rejected_image_tag", a.image_tag)
        print("탈락 — champion 그대로: " + "; ".join(reasons))
        return 1
    tag("gate", "passed")
    tag("image_tag", a.image_tag)
    tag("git_sha", a.git_sha)
    if same:
        print(f"통과 — 같은 판 v{ver}(재학습 없음), image_tag 만 {a.image_tag} 로 갱신")
        return 0
    tag("previous_champion", old.version if old else "")
    client.set_registered_model_alias(MODEL_NAME, "champion", ver)
    print(f"통과 — champion = v{ver} (image {a.image_tag})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
