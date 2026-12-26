"""릴리스 번들(releases/R*.yaml) 배포 게이트 자동 판정기 (R5 차단 실증용)."""
from __future__ import annotations

import argparse
import re
from pathlib import Path


def check_release_file(path: Path) -> list[str]:
    """외부 YAML 파서 없이도 동작하는 릴리스 게이트 검사기."""
    if not path.exists():
        return [f"릴리스 파일 없음: {path}"]
    text = path.read_text(encoding="utf-8")
    errors: list[str] = []

    if re.search(r"status\s*:\s*REJECTED", text, re.IGNORECASE):
        errors.append("릴리스 상태가 REJECTED로 표시되어 배포를 차단합니다.")
    if re.search(r"""decision\s*:\s*["']?BLOCK_DEPLOY""", text, re.IGNORECASE):
        errors.append("게이트 판정이 BLOCK_DEPLOY로 설정되어 배포를 차단합니다.")
    if re.search(r"p95_latency_ms_le_800\s*:\s*false", text, re.IGNORECASE):
        errors.append("지연 게이트 미달: p95_latency_ms_le_800=false (CPU 800ms 초과)")
    if re.search(r"g2_non_regression\s*:\s*false", text, re.IGNORECASE):
        errors.append("정확도 비열화 게이트 미달: g2_non_regression=false")
    m_drops = re.search(r"g1_model_drops\s*:\s*(\d+)", text)
    if m_drops and int(m_drops.group(1)) > 0:
        errors.append(f"필수 담보 이탈 발생: g1_model_drops={m_drops.group(1)} (>0)")
    m_oom = re.search(r"oom_count\s*:\s*(\d+)", text)
    if m_oom and int(m_oom.group(1)) > 0:
        errors.append(f"메모리 중단 발생: oom_count={m_oom.group(1)} (>0)")

    # 빈칸 또는 미치환 플레이스홀더(<...>) 차단 (#5)
    for field in ("code_commit", "data_manifest_hash", "mlflow_run_id", "image_digest"):
        m_field = re.search(rf"^{field}\s*:\s*(.*)$", text, re.MULTILINE)
        if m_field:
            val = m_field.group(1).strip().strip("\"'")
            if not val or val.lower() in {"null", "~", "tbd"} or ("<" in val and ">" in val):
                errors.append(f"필수 메타데이터 미입력 또는 플레이스홀더 잔존: {field}={val}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="릴리스 번들 배포 게이트 검증")
    parser.add_argument("release_file", help="예: releases/R1.yaml 또는 releases/R5_REJECTED.yaml")
    args = parser.parse_args()
    errs = check_release_file(Path(args.release_file))
    if errs:
        print(f"[BLOCKED] {args.release_file}")
        for e in errs:
            print(f"  - {e}")
        return 1
    print(f"[PASS] {args.release_file} 배포 게이트 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
