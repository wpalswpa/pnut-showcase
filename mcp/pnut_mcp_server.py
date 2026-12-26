"""CoreShell MCP 서버 (표준 입출력 JSON-RPC 2.0, 외부 패키지 불필요).

Claude Desktop 등 MCP 호환 AI 클라이언트가 피넛(pnut) CoreShell API를
직접 도구로 호출해 약관 근거와 원문 사실 검증 결과를 받아갈 수 있게 한다.

환경변수:
    PNUT_API_BASE (기본: https://p11.axcamp.com)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from typing import Any

API_BASE = os.environ.get("PNUT_API_BASE", "https://p11.axcamp.com").rstrip("/")
SERVER_INFO = {"name": "pnut-coreshell-mcp", "version": "1.0.0"}

TOOLS = [
    {
        "name": "search_coverage",
        "description": "일상어 사고·치료 상황으로 놓치기 쉬운 보험 담보, 면책 주의사항, 약관 원문, 병원 서류를 조회한다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "사고나 치료 상황 설명 (예: 계단에서 넘어져 손목 골절 깁스)"},
                "top_k": {"type": "integer", "default": 6, "minimum": 1, "maximum": 12},
            },
            "required": ["query"],
        },
    },
    {
        "name": "verify_fact_lock",
        "description": "쉬운 말로 바꾼 보험 안내 문장이 약관 원문 근거와 일치하고 금지된 단정 표현이 없는지 검증한다.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_clauses": {"type": "array", "items": {"type": "string"}},
                "humanized_text": {"type": "string"},
                "require_citation": {"type": "boolean", "default": True},
            },
            "required": ["source_clauses", "humanized_text"],
        },
    },
    {
        "name": "list_examples",
        "description": "피넛 CoreShell이 지원하는 자주 묻는 일상 청구 사례 목록을 반환한다.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 8, "minimum": 1, "maximum": 15}},
        },
    },
]


def _http_json(method: str, path: str, payload: dict[str, Any] | None = None, base: str = API_BASE) -> dict[str, Any]:
    url = f"{base}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=12) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_tool(name: str, args: dict[str, Any], http_fn=_http_json) -> dict[str, Any]:
    if name == "search_coverage":
        query = str(args.get("query", "")).strip()
        if len(query) < 2:
            raise ValueError("query는 2글자 이상이어야 합니다")
        return http_fn("POST", "/api/v1/ask", {"query": query, "top_k": int(args.get("top_k", 6))})
    if name == "verify_fact_lock":
        return http_fn(
            "POST",
            "/api/v1/humanize/verify",
            {
                "source_clauses": list(args.get("source_clauses") or []),
                "humanized_text": str(args.get("humanized_text") or ""),
                "require_citation": bool(args.get("require_citation", True)),
            },
        )
    if name == "list_examples":
        limit = int(args.get("limit", 8))
        return http_fn("GET", f"/api/v1/examples?limit={limit}", None)
    raise ValueError(f"알 수 없는 도구: {name}")


def handle_request(msg: dict[str, Any], http_fn=_http_json) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }
    elif method == "notifications/initialized":
        return None
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            out = call_tool(params.get("name", ""), params.get("arguments") or {}, http_fn=http_fn)
            result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "isError": False}
        except Exception as exc:
            result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        reply = handle_request(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
