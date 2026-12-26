"""요청 제한·반복 차단·장애 알림 시험 (docs/RELIABILITY.md §3)."""
import time

from fastapi.testclient import TestClient

from shellcore import api
from shellcore.engine import TermsUnavailable
from shellcore.guard import Guard, client_key


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class OkEngine:
    def ask(self, q, top_k=8):
        return {"found": True}

    def health(self):
        return {"status": "ok"}


class DownEngine(OkEngine):
    def ask(self, q, top_k=8):
        raise TermsUnavailable("down")


def _client(engine, clock=None, sender=None):
    api.engine = engine
    api.guard = Guard(clock=clock or Clock(), sender=sender)
    return TestClient(api.app)


def test_ask_rate_limit_then_window_reopens(monkeypatch):
    monkeypatch.setenv("PNUT_RATE_ASK_PER_MIN", "3")
    clock = Clock()
    c = _client(OkEngine(), clock)
    for i in range(3):
        assert c.post("/api/v1/ask", json={"query": f"깁스 {i}"}).status_code == 200
    r = c.post("/api/v1/ask", json={"query": "깁스 9"})
    assert r.status_code == 429
    assert int(r.headers["Retry-After"]) >= 1
    assert "다시 보내" in r.json()["detail"]["message"]
    clock.t += 61
    assert c.post("/api/v1/ask", json={"query": "깁스 10"}).status_code == 200


def test_limit_is_per_user_from_forwarded_header(monkeypatch):
    monkeypatch.setenv("PNUT_RATE_ASK_PER_MIN", "1")
    c = _client(OkEngine())
    a = {"X-Forwarded-For": "203.0.113.1"}
    b = {"X-Forwarded-For": "203.0.113.2"}
    assert c.post("/api/v1/ask", json={"query": "a"}, headers=a).status_code == 200
    assert c.post("/api/v1/ask", json={"query": "b"}, headers=a).status_code == 429
    assert c.post("/api/v1/ask", json={"query": "c"}, headers=b).status_code == 200


def test_k8s_private_proxy_ip_trusts_forwarded_header_while_public_ip_does_not():
    headers = {"cf-connecting-ip": "203.0.113.10", "x-forwarded-for": "203.0.113.20"}
    assert client_key("10.42.0.15", headers) == ("203.0.113.10", "cf-connecting-ip")
    assert client_key("172.16.10.2", {"x-forwarded-for": "203.0.113.20"}) == ("203.0.113.20", "x-forwarded-for")
    assert client_key("198.51.100.5", headers) == ("198.51.100.5", "peer")


def test_spoofed_left_xff_value_is_ignored():
    # 사용자가 왼쪽에 끼워 넣은 값이 아니라 가장 가까운 프록시가 붙인 오른쪽 값을 쓴다
    assert client_key("127.0.0.1", {"x-forwarded-for": "1.1.1.1, 198.51.100.7"}) == ("198.51.100.7", "x-forwarded-for")
    assert client_key("127.0.0.1", {"cf-connecting-ip": "198.51.100.9", "x-forwarded-for": "1.1.1.1"})[1] == "cf-connecting-ip"
    # 우리 프록시가 아닌 곳에서 온 요청은 헤더를 믿지 않는다
    assert client_key("192.0.2.50", {"x-forwarded-for": "1.1.1.1"}) == ("192.0.2.50", "peer")


def test_long_query_rejected_with_korean_message():
    c = _client(OkEngine())
    r = c.post("/api/v1/ask", json={"query": "가" * 501})
    assert r.status_code == 400 and "500자" in r.json()["detail"]["message"]
    assert c.post("/api/v1/ask", json={"query": "가" * 500}).status_code == 200


def test_same_query_repeated_is_blocked():
    c = _client(OkEngine())
    for _ in range(5):
        assert c.post("/api/v1/ask", json={"query": "깁스를 했어요"}).status_code == 200
    r = c.post("/api/v1/ask", json={"query": " 깁스를  했어요 "})  # 공백만 다른 같은 글
    assert r.status_code == 429 and "같은 질문" in r.json()["detail"]["message"]
    assert c.post("/api/v1/ask", json={"query": "손목이 부러졌어요"}).status_code == 200


def test_feedback_rate_limited(monkeypatch):
    monkeypatch.setenv("PNUT_RATE_FEEDBACK_PER_MIN", "2")
    monkeypatch.setattr(api, "_record_feedback_event", lambda req: {"ok": True})
    c = _client(OkEngine())
    body = {"query": "깁스", "helpful": True}
    assert [c.post("/api/v1/feedback", json=body).status_code for _ in range(3)] == [200, 200, 429]


def test_alert_after_three_consecutive_503_once(monkeypatch):
    monkeypatch.setenv("PNUT_SLACK_WEBHOOK_URL", "https://hooks.example.invalid/x")
    sent = []
    c = _client(DownEngine(), sender=lambda url, text: sent.append(text))
    for i in range(5):
        assert c.post("/api/v1/ask", json={"query": f"q{i}"}).status_code == 503
    time.sleep(0.2)  # 알림은 별도 스레드에서 보낸다
    assert len(sent) == 1 and "503" in sent[0] and "q0" not in sent[0]  # 질문 원문은 넣지 않는다


def test_success_resets_failure_streak(monkeypatch):
    monkeypatch.setenv("PNUT_SLACK_WEBHOOK_URL", "https://hooks.example.invalid/x")
    sent = []
    g = Guard(clock=Clock(), sender=lambda url, text: sent.append(text))
    assert [g.alerter.record(s) for s in (503, 503, 200, 503, 503)] == [False] * 5
    assert g.alerter.record(503) is True


def test_no_webhook_no_alert():
    g = Guard(clock=Clock(), sender=lambda url, text: (_ for _ in ()).throw(AssertionError("sent")))
    assert not any(g.alerter.record(503) for _ in range(5))


def test_health_exposes_key_source_not_ip():
    c = _client(OkEngine())
    c.post("/api/v1/ask", json={"query": "깁스"}, headers={"X-Forwarded-For": "203.0.113.1"})
    rl = c.get("/api/health").json()["rate_limit"]
    assert rl["key_source"] == "x-forwarded-for" and "203.0.113.1" not in str(rl)
