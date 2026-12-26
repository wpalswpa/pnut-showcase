"""CoreShell MCP 서버 단위 테스트."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pnut_mcp_server as srv  # noqa: E402


class TestPnutMcpServer(unittest.TestCase):
    def test_initialize_and_list_tools(self) -> None:
        init = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "pnut-coreshell-mcp")
        listed = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(names, ["search_coverage", "verify_fact_lock", "list_examples"])

    def test_search_coverage_calls_api_and_validates_short_query(self) -> None:
        calls = []

        def fake_http(method: str, path: str, payload=None):
            calls.append((method, path, payload))
            return {"found": True, "hidden_riders": [{"rider": "골절진단비"}]}

        ok = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "search_coverage", "arguments": {"query": "손목 골절 깁스", "top_k": 4}},
            },
            http_fn=fake_http,
        )
        self.assertFalse(ok["result"]["isError"])
        self.assertEqual(calls[0][0], "POST")
        self.assertEqual(calls[0][1], "/api/v1/ask")
        body = json.loads(ok["result"]["content"][0]["text"])
        self.assertTrue(body["found"])

        bad = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "search_coverage", "arguments": {"query": "암"}},
            },
            http_fn=fake_http,
        )
        self.assertTrue(bad["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
