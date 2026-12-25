"""A programmable stand-in for the Anthropic Messages API, for end-to-end tests.

It serves real HTTP (JSON and streaming), so both the Anthropic SDK and the
Claude Code CLI can talk to it through ANTHROPIC_BASE_URL. A ``responder``
function receives each request body and returns a ``Reply``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass
class Reply:
    text: str = "ok"
    tool_name: str | None = None
    tool_input: dict = field(default_factory=dict)
    input_tokens: int = 10


def new_user_text(body: dict) -> str:
    """JSON of the user messages added since the last assistant message.

    Claude Code appends mid-conversation ``system`` messages, so the last
    message in a request is often not the user's.
    """
    messages = body.get("messages", [])
    last_assistant = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=-1)
    return json.dumps([m for m in messages[last_assistant + 1 :] if m.get("role") == "user"])


class MockAPI:
    def __init__(self, responder=None):
        self.responder = responder or (lambda body: Reply())
        self.requests: list[dict] = []
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload):
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_HEAD(self):
                self._json({})

            def do_GET(self):
                self._json({"data": []})

            def do_POST(self):
                length = int(self.headers.get("content-length", 0))
                body = json.loads(self.rfile.read(length) or b"{}")
                if "count_tokens" in self.path:
                    return self._json({"input_tokens": 100})
                if "/v1/messages" not in self.path:
                    return self._json({})
                structured = any(t.get("name") == "StructuredOutput" for t in body.get("tools", []))
                if structured and "tool_result" in new_user_text(body):
                    reply = Reply("done")  # the answer was already given through the tool
                else:
                    mock.requests.append(body)
                    reply = mock.responder(body)
                    if structured and not reply.tool_name:  # how claude --json-schema wants its answer
                        reply = replace(reply, tool_name="StructuredOutput", tool_input=json.loads(reply.text))
                number = len(mock.requests)
                if reply.tool_name:
                    block = {"type": "tool_use", "id": f"toolu_{number}", "name": reply.tool_name, "input": {}}
                    delta = {"type": "input_json_delta", "partial_json": json.dumps(reply.tool_input)}
                    stop = "tool_use"
                else:
                    block = {"type": "text", "text": ""}
                    delta = {"type": "text_delta", "text": reply.text}
                    stop = "end_turn"
                message = {
                    "id": f"msg_{number}",
                    "type": "message",
                    "role": "assistant",
                    "model": body.get("model"),
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": reply.input_tokens, "output_tokens": 1},
                }
                if not body.get("stream"):
                    full = dict(block, input=reply.tool_input) if reply.tool_name else dict(block, text=reply.text)
                    return self._json(dict(message, content=[full], stop_reason=stop))
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                events = [
                    ("message_start", {"message": message}),
                    ("content_block_start", {"index": 0, "content_block": block}),
                    ("content_block_delta", {"index": 0, "delta": delta}),
                    ("content_block_stop", {"index": 0}),
                    ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}),
                    ("message_stop", {}),
                ]
                for name, data in events:
                    self.wfile.write(f"event: {name}\ndata: {json.dumps(dict(data, type=name))}\n\n".encode())
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
