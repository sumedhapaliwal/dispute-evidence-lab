"""Run the adapter through the real Anthropic SDK against a local stub server.

This checks request and response wiring only. The "model reply" is canned.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dispute_lab.agents.controller import tool_definitions
from dispute_lab.agents.providers import AnthropicProvider

anthropic = pytest.importorskip("anthropic")

REPLY = {
    "id": "msg_stub",
    "type": "message",
    "role": "assistant",
    "model": "stub-model",
    "content": [{"type": "tool_use", "id": "toolu_1", "name": "get_case", "input": {"case_id": "c"}}],
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {"input_tokens": 11, "output_tokens": 4},
}


class Stub(BaseHTTPRequestHandler):
    bodies: list = []

    def do_POST(self):
        self.bodies.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
        payload = json.dumps(REPLY).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


def test_adapter_round_trip_through_the_sdk():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = anthropic.Anthropic(
            api_key="stub-not-a-key",
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            max_retries=0,
        )
        provider = AnthropicProvider("stub-model", client)
        messages = [{"role": "user", "content": "go"}]
        turn = provider.complete("system", messages, tool_definitions(), 100, 10)
        assert turn.tool_calls[0].name == "get_case" and turn.input_tokens == 11
        # The assistant blocks must be accepted back on the next request.
        messages += [
            {"role": "assistant", "content": turn.assistant_content},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "{}"}]},
        ]
        provider.complete("system", messages, tool_definitions(), 100, 10)
        assert Stub.bodies[1]["messages"][1]["content"][0]["type"] == "tool_use"
        assert {t["name"] for t in Stub.bodies[0]["tools"]} >= {"propose_resolution", "finish_investigation"}
    finally:
        server.shutdown()
        server.server_close()
