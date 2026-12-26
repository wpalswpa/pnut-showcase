"""① 인코딩 모듈의 비보험 문맥 필터(ARCHITECTURE 2.18.1).

담보 낱말이 우연히 섞였을 뿐 보험과 무관한 질문을 검색 전에 거절(Abstain)한다.
학습된 분류기가 아니라 낱말 목록 하나다. 목록은 mlops/abstain/build_words.py 가 공개 말뭉치로 고르며,
고를 때 평가셋을 읽지 않는다. 병명·사례 분기는 없다. 담보를 고르거나 윤문하지 않는다.
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

WORDS_FILE = Path(__file__).resolve().parents[1] / "data" / "context_words_v2.json"
_WORD = re.compile(r"[가-힣]+")
# 이 말이 있으면 보험 질문으로 보고 거절하지 않는다
_ASKS = re.compile("보험|보상|보장|특약|약관|담보|청구|진단비|실손|지급")
_JOSA = re.compile(
    "(?:이라는|으로|에서|에게|까지|부터|이랑|하고|라는|이라고|라고|이나|들이|들은"
    "|은|는|이|가|을|를|에|로|도|만|와|과|의|나|야|요|인|들)?"
)

# 때를 나타내는 말은 사고 이야기에도 흔해 목록에 넣지 않는다
TIME_WORDS = frozenset("가을 겨울 봄 여름 새벽 아침 점심 저녁 오전 오후 주말 평일 휴가 작년 올해 내년 시절 시즌 순간 최후 후반 초반 오늘 내일 어제 크리스마스 명절".split())


def enabled() -> bool:
    """환경변수 PNUT_CONTEXT_FILTER 가 없거나 1 이면 켠다. 0 이면 끈다."""
    return os.environ.get("PNUT_CONTEXT_FILTER", "1") != "0"


def tells_event(query: str) -> bool:
    """겪은 일을 과거형으로 알리는 문장인가(넘어졌어요, 다쳤는데). 이런 질문은 사고일 수 있어 거절하지 않는다.
    상태를 나타내는 있·였·이었과 추측의 겠은 세지 않는다."""
    for i, ch in enumerate(query):
        if "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 == 20 and ch not in "있였겠" and query[i - 1:i + 1] != "이었":
            return True
    return False


def asks_insurance(query: str) -> bool:
    return bool(_ASKS.search(query))


def find_words(query: str, vocab) -> list[str]:
    """어절마다 «목록의 낱말 + 조사» 로 딱 떨어지는 가장 긴 낱말. 낱말의 일부만 맞으면 세지 않는다."""
    out = []
    for w in _WORD.findall(query):
        for i in range(min(len(w), 8), 1, -1):
            if w[:i] in vocab and _JOSA.fullmatch(w[i:]):
                out.append(w[:i])
                break
    return out


@lru_cache(maxsize=1)
def load_words() -> frozenset[str]:
    """목록 파일이 없으면 빈 목록이다(아무것도 거절하지 않는다)."""
    if not WORDS_FILE.is_file():
        return frozenset()
    return frozenset(json.loads(WORDS_FILE.read_text(encoding="utf-8"))["words"])


def is_off_topic(query: str, words=None, event_guard: bool = True) -> bool:
    if asks_insurance(query) or (event_guard and tells_event(query)):
        return False
    return bool(find_words(query, load_words() if words is None else words))


def should_refuse(query: str) -> bool:
    """서비스가 부르는 곳. 스위치가 꺼져 있으면 늘 거짓이다."""
    return enabled() and is_off_topic(query)
