import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bantay.loop import RunConfig, execute

HERE = __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__)))
DATA = HERE + "/data"

REPLIES = [
    {"name": "list_appointments", "arguments": {"window_hours": 24}},
    {"name": "get_patient_record", "arguments": {"patient_id": "P001"}},
    None,  # final answer
]


class _Stub(BaseHTTPRequestHandler):
    calls = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        assert body.get("tools"), "the agent must send tool schemas"
        index = _Stub.calls
        _Stub.calls += 1
        reply = REPLIES[index] if index < len(REPLIES) else None
        if reply is None:
            message = {"role": "assistant", "content": "panel complete"}
        else:
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_%d" % index, "type": "function",
                "function": {"name": reply["name"],
                             "arguments": json.dumps(reply["arguments"])}}]}
        payload = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.mark.skipif(not __import__("os").path.isdir(DATA + "/fhir"), reason="no dataset")
def test_live_model_path_dispatches_real_tools(tmp_path, monkeypatch):
    _Stub.calls = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("BANTAY_API_KEY", "stub-key")
        monkeypatch.setenv("BANTAY_BASE_URL", "http://127.0.0.1:%d" % port)
        monkeypatch.setenv("BANTAY_MODEL", "stub-model")
        monkeypatch.setenv("MOCK_LLM", "0")
        monkeypatch.setenv("BANTAY_ALLOWED_HOSTS", "127.0.0.1")
        result = execute(RunConfig(data_dir=DATA, runs_dir=str(tmp_path),
                                   mock=False, quiet=True))
        assert result["status"] == "done"
        assert result["reason"] == "model finished"
        assert result["steps"] == 2
        names = [json.loads(l)["data"]["call"]["name"]
                 for l in open(result["run_dir"] + "/journal.jsonl", encoding="utf-8")
                 if json.loads(l)["type"] == "step_proposed"]
        assert names == ["list_appointments", "get_patient_record"]
        assert _Stub.calls == 3
    finally:
        server.shutdown()
        server.server_close()


def test_live_path_refuses_host_outside_allowlist(monkeypatch, tmp_path):
    monkeypatch.setenv("BANTAY_API_KEY", "k")
    monkeypatch.setenv("BANTAY_BASE_URL", "https://not-allowed.example")
    monkeypatch.setenv("BANTAY_MODEL", "m")
    monkeypatch.setenv("MOCK_LLM", "0")
    monkeypatch.setenv("BANTAY_ALLOWED_HOSTS", "127.0.0.1")
    result = execute(RunConfig(data_dir=DATA, runs_dir=str(tmp_path), mock=False, quiet=True))
    assert result["status"] == "failed"
    journal = result["run_dir"] + "/journal.jsonl"
    errors = [json.loads(l)["data"]["error"]["code"]
              for l in open(journal, encoding="utf-8")
              if json.loads(l)["type"] == "step_error"]
    assert errors and errors[0] == "llm_error"
