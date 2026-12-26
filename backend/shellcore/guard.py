"""오픈 베타 요청 방어와 장애 알림 (docs/RELIABILITY.md).

- 사용자(IP)별 1분 미끄러지는 창 요청 제한
- 같은 글 반복 제한
- 연속 5xx 시 Slack Webhook 알림
운영 API 는 워커 1개라 프로세스 메모리에 센다.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import threading
import time
import urllib.request
from collections import defaultdict, deque
from typing import Callable

WINDOW_SEC = 60.0
MAX_QUERY_CHARS = 500
REPEAT_LIMIT = 5
ALERT_AFTER_CONSECUTIVE = 3
ALERT_COOLDOWN_SEC = 600.0
STORE_ALERT_AFTER = 5  # 질문 저장이 연속으로 이만큼 실패하면 알린다(RELIABILITY 2-4-1)
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except ValueError:
        return default


_TRUSTED_PROXY_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
)


def _is_trusted_proxy(peer: str) -> bool:
    if peer in _LOOPBACK:
        return True
    try:
        ip = ipaddress.ip_address(peer)
        return any(ip in net for net in _TRUSTED_PROXY_NETS)
    except ValueError:
        return False


def client_key(peer: str | None, headers) -> tuple[str, str]:
    """(키, 출처). 접속 주소가 루프백 또는 클러스터 내부망(K8s Ingress/프록시)일 때만 전달 헤더를 믿는다."""
    peer = peer or "unknown"
    if _is_trusted_proxy(peer):
        cf = (headers.get("cf-connecting-ip") or "").strip()
        if cf:
            return cf, "cf-connecting-ip"
        xff = [p.strip() for p in (headers.get("x-forwarded-for") or "").split(",") if p.strip()]
        if xff:
            return xff[-1], "x-forwarded-for"
        xr = (headers.get("x-real-ip") or "").strip()
        if xr:
            return xr, "x-real-ip"
    return peer, "peer"


class SlidingWindow:
    """키별 최근 WINDOW_SEC 안의 요청 시각을 들고 한도를 판정한다."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> int:
        """허용이면 0, 막히면 다시 보낼 수 있을 때까지 남은 초(1 이상)."""
        now = self.clock()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] >= WINDOW_SEC:
                q.popleft()
            if len(q) >= limit:
                return max(1, int(WINDOW_SEC - (now - q[0])) + 1)
            q.append(now)
            if len(self._hits) > 50_000:  # 오래된 키 정리(메모리 상한)
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] >= WINDOW_SEC]:
                    del self._hits[k]
            return 0


def normalize_query(q: str) -> str:
    return re.sub(r"\s+", "", q).lower()


class FailureAlerter:
    """연속 5xx 를 세다가 기준에 닿으면 Slack 으로 한 번 알린다(쿨다운 동안 다시 안 보냄)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 sender: Callable[[str, str], None] | None = None):
        self.clock = clock
        self.sender = sender or _post_slack
        self.consecutive = 0
        self._last: dict[str, float] = {}  # 알림 종류별 마지막 시각
        self.last_result = "none"  # none | sent | failed
        self._lock = threading.Lock()

    def record(self, status: int) -> bool:
        """알림을 보냈으면 True."""
        with self._lock:
            if status < 500:
                self.consecutive = 0
                return False
            self.consecutive += 1
            count = self.consecutive
        if count < ALERT_AFTER_CONSECUTIVE:
            return False
        return self._notify("ask", f":rotating_light: [pnut] /api/v1/ask 가 {status} 를 {count}번 연속 반환했습니다 "
                            f"({time.strftime('%Y-%m-%d %H:%M:%S')}). /api/health 를 확인하세요.")

    def store_failed(self, failures: int, pending: int) -> bool:
        """질문 저장이 연속으로 실패할 때 부른다. 질문 문장과 오류 원문은 넣지 않는다."""
        if failures < STORE_ALERT_AFTER:
            return False
        return self._notify("store", f":warning: [pnut] 질문 기록을 BigQuery 에 {failures}번 연속 저장하지 못했습니다. "
                            f"밀린 기록 {pending}건 ({time.strftime('%Y-%m-%d %H:%M:%S')}). /api/health 의 question_store 를 확인하세요.")

    def _notify(self, kind: str, text: str) -> bool:
        url = os.environ.get("PNUT_SLACK_WEBHOOK_URL", "").strip()
        with self._lock:
            now = self.clock()
            if not url or now - self._last.get(kind, -1e18) < ALERT_COOLDOWN_SEC:
                return False
            self._last[kind] = now
        threading.Thread(target=self._safe_send, args=(url, text), daemon=True).start()
        return True

    def _safe_send(self, url: str, text: str) -> None:
        try:
            self.sender(url, text)
            self.last_result = "sent"
        except Exception:
            self.last_result = "failed"  # 알림 실패가 사용자 응답을 막지 않는다


def _post_slack(url: str, text: str) -> None:
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=5).read()


class Guard:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 sender: Callable[[str, str], None] | None = None):
        self.rate = SlidingWindow(clock)
        self.repeat = SlidingWindow(clock)
        self.alerter = FailureAlerter(clock, sender)
        self.last_key_source = "none"

    def limits(self) -> dict[str, int]:
        return {"ask_per_min": _env_int("PNUT_RATE_ASK_PER_MIN", 20),
                "feedback_per_min": _env_int("PNUT_RATE_FEEDBACK_PER_MIN", 30),
                "tool_per_min": _env_int("PNUT_RATE_TOOL_PER_MIN", 60)}

    def check(self, route: str, peer: str | None, headers, query: str | None = None) -> tuple[int, str, int] | None:
        """막을 때 (상태 코드, 안내 문구, Retry-After 초), 통과면 None."""
        key, src = client_key(peer, headers)
        self.last_key_source = src
        if query is not None and len(query.strip()) > MAX_QUERY_CHARS:
            return 400, f"상황을 {MAX_QUERY_CHARS}자 안으로 줄여서 다시 적어 주세요.", 0
        limit = self.limits()[f"{route}_per_min"]  # route: ask | feedback | tool
        wait = self.rate.hit(f"{route}:{key}", limit)
        if wait:
            return 429, f"요청이 너무 많아 잠시 막았습니다. {wait}초 뒤에 다시 보내 주세요.", wait
        if query is not None and route == "ask":
            wait = self.repeat.hit(f"rep:{key}:{normalize_query(query)}", REPEAT_LIMIT)
            if wait:
                return 429, f"같은 질문이 여러 번 반복되어 잠시 막았습니다. {wait}초 뒤에 다시 보내 주세요.", wait
        return None

    def health(self) -> dict[str, object]:
        return {**self.limits(), "key_source": self.last_key_source,
                "alert_configured": bool(os.environ.get("PNUT_SLACK_WEBHOOK_URL", "").strip()),
                "alert_last": self.alerter.last_result}


def _test_alert() -> int:
    """시험 알림 한 번. 실패해도 주소가 화면에 나오지 않게 오류 종류만 적는다."""
    url = os.environ.get("PNUT_SLACK_WEBHOOK_URL", "").strip()
    if not url:
        print("TEST_ALERT_OFF PNUT_SLACK_WEBHOOK_URL 없음")
        return 1
    try:
        _post_slack(url, ":white_check_mark: [pnut] 시험 알림입니다. 이 글이 보이면 장애 알림이 연결된 것입니다.")
    except Exception as exc:
        print("TEST_ALERT_FAILED", type(exc).__name__, getattr(exc, "code", ""))
        return 1
    print("TEST_ALERT_SENT")
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_test_alert() if sys.argv[1:] == ["--test-alert"] else "사용법: python -m shellcore.guard --test-alert")
