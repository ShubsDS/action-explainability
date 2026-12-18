"""The job queue that runs on the rented machine (scripts/vast_relay.py): a job that asks for
`top_logprobs` keeps the first token's candidates, a sample keeps token ids only, and the stop
guards are untouched. fastapi and uvicorn are not installed on the laptop, so they are stubbed;
vLLM is a fake httpx transport. Nothing here reaches a server."""
import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

import httpx
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vast_relay.py"


class _HTTPException(Exception):
    def __init__(self, status, detail=""):
        super().__init__(status, detail)
        self.status_code = status


class _App:
    def __getattr__(self, name):            # @app.post(...), @app.get(...), @app.on_event(...)
        return lambda *a, **k: (lambda f: f)


@pytest.fixture
def relay(tmp_path, monkeypatch):
    fastapi = types.SimpleNamespace(FastAPI=_App, HTTPException=_HTTPException, Request=object)
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=None))
    monkeypatch.setenv("WORK", str(tmp_path))
    monkeypatch.setenv("VLLM_API_KEY", "k")
    spec = importlib.util.spec_from_file_location("vast_relay_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sse(chunks):
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


TOPS = {"token_id:100": -0.2, "token_id:102": -1.8, "token_id:104": -6.0}
READOUT_STREAM = [{"choices": [{"text": "No", "finish_reason": None, "logprobs": {
                      "tokens": ["token_id:102"], "token_logprobs": [-1.8], "top_logprobs": [TOPS], "text_offset": [0]}}]},
                  {"choices": [{"text": "", "finish_reason": "length", "stop_reason": None,
                                "logprobs": {"tokens": [], "token_logprobs": [], "top_logprobs": [], "text_offset": []}}]},
                  {"choices": [], "usage": {"completion_tokens": 1}}]


def _fake_vllm(relay, chunks, seen):
    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=_sse(chunks))
    relay.http = httpx.AsyncClient(base_url="http://vllm", transport=httpx.MockTransport(handler))


class _Req:
    def __init__(self, payload, key="k"):
        self.payload, self.headers = payload, {"authorization": f"Bearer {key}"}

    async def json(self):
        return self.payload


def _submit_and_finish(relay, payload):
    async def go():
        relay.sem = asyncio.Semaphore(relay.CONCURRENCY)
        assert await relay.submit(_Req(payload)) == {"status": "running"}
        await relay.active[payload["id"]]
        return await relay.result(payload["id"], _Req({}))
    return asyncio.run(go())


def test_a_job_asking_for_candidates_keeps_them_and_a_sample_does_not(relay):
    seen = []
    _fake_vllm(relay, READOUT_STREAM, seen)
    got = _submit_and_finish(relay, {"id": "ro1", "body": {"prompt": [1, 2], "max_tokens": 1, "logprobs": 20},
                                     "top_logprobs": True})
    assert got["status"] == "done"
    res = got["result"]
    assert res["logprob_tokens"] == ["token_id:102"] and res["top_logprobs"] == [TOPS] and res["finish_reason"] == "length"
    assert seen[0]["stream"] is True and seen[0]["logprobs"] == 20 and seen[0]["prompt"] == [1, 2]
    assert "top_logprobs" not in seen[0]                         # the flag is the relay's, never sent to vLLM
    plain = _submit_and_finish(relay, {"id": "s1", "body": {"prompt": [1, 2], "max_tokens": 1, "logprobs": 1}})
    assert "top_logprobs" not in plain["result"]                  # samples stay as small as before
    assert relay.stats["finished"] == 2 and relay.stats["errors"] == 0


def test_a_done_job_is_never_run_twice(relay):
    seen = []
    _fake_vllm(relay, READOUT_STREAM, seen)
    _submit_and_finish(relay, {"id": "ro1", "body": {"prompt": [1]}, "top_logprobs": True})
    assert asyncio.run(relay.submit(_Req({"id": "ro1", "body": {"prompt": [1]}, "top_logprobs": True}))) == {"status": "done"}
    assert len(seen) == 1


def test_the_stop_guards_are_unchanged(relay):
    """The deadline and the idle stop read the same settings as before; the guard is not touched."""
    import inspect
    src = inspect.getsource(relay._guard)
    assert "STOP_AT and now >= STOP_AT" in src and "IDLE_STOP_MIN * 60" in src and "not active" in src
    assert relay.IDLE_STOP_MIN == 45.0
