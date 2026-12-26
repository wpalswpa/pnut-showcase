"""ShellCore 휴머나이징(윤문 처리) 원문 사실 검증기.

딱딱한 전문 조항을 쉬운 말로 풀어 쓰는 과정에서
1) 원문에 없는 금액·비율·기간·질병코드(KCD)를 지어내거나 바꾸지 않았는지,
2) 근거 인용 번호([1], [2])가 붙어 있는지,
3) 보험금 지급을 확정 단정하는 금지 표현을 쓰지 않았는지
결정론적으로 검증한다.
"""
from __future__ import annotations

import re
from typing import Any

MONEY_OR_RATE_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:원|만원|천원|억원|%|배|종)")
DURATION_RE = re.compile(r"\d+\s*(?:일|주|개월|년)")
KCD_RE = re.compile(r"\b[A-Z]\d{2}(?:\.\d)?\b")
CITATION_RE = re.compile(r"\[\d+\]")

FORBIDDEN_GUARANTEE_PATTERNS = [
    r"반드시\s*(?:지급|보상|받을\s*수)",
    r"100%\s*(?:지급|보상|받을\s*수)",
    r"무조건\s*(?:지급|보상|나옵니다|받습니다|보장)",
    r"확정적으로\s*(?:지급|보상)",
    r"틀림없이\s*(?:지급|보상|받습니다|받을\s*수|나옵니다)",
    r"꼭\s*(?:보상|지급)(?:됩니다|받습니다|해\s*드립니다)",
    r"전액\s*(?:지급|보상)(?:됩니다|받습니다|받을\s*수)",
]

# RAGTruth 기반 보험 도메인 4대 표준 오류 코드
ERR_CONDITION_NUM_MISMATCH = "ERR_CONDITION_NUM_MISMATCH"
ERR_EXCLUSION_OMISSION = "ERR_EXCLUSION_OMISSION"
ERR_UNSUPPORTED_GUARANTEE = "ERR_UNSUPPORTED_GUARANTEE"
ERR_CROSS_POLICY_CONTAM = "ERR_CROSS_POLICY_CONTAM"

_CONDITION_KEYWORDS = ("입원", "통원", "수술", "진단", "사망", "후유장해", "골절", "화상", "응급")
_SRC_EXCLUSION_CUES = (
    "지급하지 아니",
    "보상하지 아니",
    "지급하지 않",
    "보상하지 않",
    "면책",
    "감액",
    "대기기간",
)
_ANS_EXCLUSION_CUES = (
    "지급하지",
    "보상하지",
    "않습니다",
    "않음",
    "안 됨",
    "면책",
    "감액",
    "대기기간",
    "제외",
    "제한",
    "주의",
    "확인 필요",
)


def _norm_tokens(pattern: re.Pattern[str], text: str) -> set[str]:
    return {re.sub(r"\s+", "", m.group(0)) for m in pattern.finditer(text)}


def _split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[.!?\n;·]+", text) if s.strip()]


def _extract_condition_num_pairs(text: str) -> list[tuple[set[str], set[str]]]:
    pairs: list[tuple[set[str], set[str]]] = []
    for sent in _split_sentences(text):
        conds = {kw for kw in _CONDITION_KEYWORDS if kw in sent}
        nums = _norm_tokens(MONEY_OR_RATE_RE, sent) | _norm_tokens(DURATION_RE, sent)
        if conds and nums:
            pairs.append((conds, nums))
    return pairs


def verify_humanized_answer(
    source_clauses: list[str],
    humanized_text: str,
    require_citation: bool = True,
) -> dict[str, Any]:
    """윤문 결과와 원문 조항의 원자적 사실(조건·수치·면책·인용)을 대조해 위반 목록과 오류 코드를 반환한다."""
    src_joined = "\n".join(source_clauses)
    errors: list[str] = []
    error_codes: list[str] = []

    def _add_error(code: str, msg: str) -> None:
        errors.append(msg)
        if code not in error_codes:
            error_codes.append(code)

    if not humanized_text or not humanized_text.strip():
        return {
            "passed": False,
            "citation_count": 0,
            "locked_facts_checked": {"money_or_rate": [], "durations": [], "kcd_codes": []},
            "errors": ["윤문 결과가 비어 있습니다."],
            "error_codes": [ERR_UNSUPPORTED_GUARANTEE],
        }

    # 1. 근거 인용 번호 검사 및 범위 초과 인용 검사
    citations = CITATION_RE.findall(humanized_text)
    if require_citation and not citations:
        _add_error(ERR_UNSUPPORTED_GUARANTEE, "근거 인용 번호([1] 등)가 누락되었습니다.")
    if source_clauses and citations:
        max_idx = len(source_clauses)
        out_of_range = [c for c in citations if int(c[1:-1]) < 1 or int(c[1:-1]) > max_idx]
        if out_of_range:
            _add_error(ERR_CROSS_POLICY_CONTAM, f"제공된 원문 범위를 벗어난 인용 번호 감지: {sorted(set(out_of_range))}")

    # 2. 금액·비율·배수 변조/지어냄 검사
    src_money = _norm_tokens(MONEY_OR_RATE_RE, src_joined)
    ans_money = _norm_tokens(MONEY_OR_RATE_RE, humanized_text)
    extra_money = sorted(ans_money - src_money)
    if extra_money:
        _add_error(ERR_CONDITION_NUM_MISMATCH, f"원문에 없는 금액·비율·종 표현 감지: {extra_money}")

    # 3. 기간 변조/지어냄 검사
    src_dur = _norm_tokens(DURATION_RE, src_joined)
    ans_dur = _norm_tokens(DURATION_RE, humanized_text)
    extra_dur = sorted(ans_dur - src_dur)
    if extra_dur:
        _add_error(ERR_CONDITION_NUM_MISMATCH, f"원문에 없는 기간 표현 감지: {extra_dur}")

    # 4. 조건-수치 교차 오매칭 검사 (원문이 있을 때만)
    if src_joined.strip():
        src_pairs = _extract_condition_num_pairs(src_joined)
        ans_pairs = _extract_condition_num_pairs(humanized_text)
        if src_pairs and ans_pairs:
            for ans_conds, ans_nums in ans_pairs:
                for num in ans_nums:
                    matching_src_conds: set[str] = set()
                    for src_conds, src_nums in src_pairs:
                        if num in src_nums:
                            matching_src_conds |= src_conds
                    if matching_src_conds and not (ans_conds & matching_src_conds):
                        _add_error(
                            ERR_CONDITION_NUM_MISMATCH,
                            f"조건-수치 교차 오매칭 감지: '{num}'이 원문 조건({sorted(matching_src_conds)})이 아닌 {sorted(ans_conds)}과 결합됨",
                        )

    # 5. 질병코드(KCD) 변조/지어냄 검사
    src_kcd = _norm_tokens(KCD_RE, src_joined)
    ans_kcd = _norm_tokens(KCD_RE, humanized_text)
    extra_kcd = sorted(ans_kcd - src_kcd)
    if extra_kcd:
        _add_error(ERR_CROSS_POLICY_CONTAM, f"원문에 없는 질병코드 감지: {extra_kcd}")

    # 6. 면책·부정·감액 조건 누락 검사 (원문이 있을 때만)
    if src_joined.strip():
        has_src_exclusion = any(cue in src_joined for cue in _SRC_EXCLUSION_CUES)
        has_ans_exclusion = any(cue in humanized_text for cue in _ANS_EXCLUSION_CUES)
        if has_src_exclusion and not has_ans_exclusion:
            _add_error(ERR_EXCLUSION_OMISSION, "원문의 면책·지급제외·감액·대기기간 조건이 요약에서 누락되었습니다.")

    # 7. 지급 확정 단정 금지 표현 검사 (완곡 단정 포함)
    for pat in FORBIDDEN_GUARANTEE_PATTERNS:
        if re.search(pat, humanized_text):
            _add_error(ERR_UNSUPPORTED_GUARANTEE, f"지급 확정 단정 금지 표현 감지: {pat}")

    return {
        "passed": len(errors) == 0,
        "citation_count": len(citations),
        "locked_facts_checked": {
            "money_or_rate": sorted(ans_money),
            "durations": sorted(ans_dur),
            "kcd_codes": sorted(ans_kcd),
        },
        "errors": errors,
        "error_codes": error_codes,
    }
