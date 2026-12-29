"""How many model calls a review makes at once, and how many times it waits in a row.

Speed is asserted as counts, never seconds: :class:`_WaveLLM` holds every call
until no more arrive, so one "wave" is one wait for the model.
"""
from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace

import pytest

from prxref import llm_backends, orchestrator, systemic
from prxref.llm_backends import AUTO_PARALLEL_CALLS, LLMError, OpenAICompatClient
from prxref.orchestrator import MAX_WORKERS, orchestrate_review
from tests.test_llm_backends import _resp, _streamable
from tests.test_orchestrator import REF, FakeForge, FakeLLM, _added_file_diff

SETTLE_S = 0.15


@pytest.fixture(autouse=True)
def _sweep_calls_the_model(contract_stubs, monkeypatch):
    """The shared sweep stub answers without a call; here the sweep is one."""

    def sweep(llm, digest, **kwargs):
        reply = llm.invoke(system="sweep", user="[]")
        return [], {"error": "", "model": reply.model}

    monkeypatch.setattr(orchestrator.reviewer, "review_systemic", sweep)


def _diff(files: int) -> str:
    return "".join(_added_file_diff(f"src/m{i}.py", 5) for i in range(files))


class _WaveLLM(FakeLLM):
    """Releases the calls waiting on it together, once no new one has arrived for a moment."""

    def __init__(self, findings=None):
        super().__init__(findings)
        self.cond = threading.Condition()
        self.waiting = 0
        self.waves = 0
        self.widest = 0
        self.order: list[str] = []

    def invoke(self, system, user, **kwargs):
        with self.cond:
            self.order.append("sweep" if system == "sweep" else user)
            self.waiting += 1
            self.widest = max(self.widest, self.waiting)
            wave = self.waves
            self.cond.notify_all()
            while self.waves == wave:
                before = self.waiting
                if not self.cond.wait(SETTLE_S) and self.waves == wave and self.waiting == before:
                    self.waves += 1
                    self.waiting = 0
                    self.cond.notify_all()
        return super().invoke(system, user, **kwargs)


class _WideWaveLLM(_WaveLLM):
    """A client that opts in, as the openai-compat one does."""

    def auto_parallel(self, fallback):
        return self, AUTO_PARALLEL_CALLS


def _review(llm, files, **kwargs):
    kwargs.setdefault("max_files_per_chunk", 1)
    return orchestrate_review(FakeForge(diff=_diff(files)), REF, llm, post=False, **kwargs)


def _finding_rows(result):
    return [(f.file, f.line, f.severity, f.title) for f in result["findings_active"]]


class TestWaitsInARow:
    def test_a_small_review_waits_once(self):
        llm = _WaveLLM()
        _review(llm, 1)
        assert (llm.calls, llm.waves) == (2, 1)

    def test_a_review_that_fills_the_width_waits_once(self):
        llm = _WideWaveLLM()
        _review(llm, AUTO_PARALLEL_CALLS - 1)
        assert (llm.calls, llm.waves, llm.widest) == (AUTO_PARALLEL_CALLS, 1, AUTO_PARALLEL_CALLS)

    def test_the_sweep_counts_toward_the_limit(self):
        llm = _WaveLLM()
        _review(llm, 4, max_workers=4)
        assert (llm.calls, llm.waves, llm.widest) == (5, 2, 4)

    def test_one_worker_never_has_two_calls_and_keeps_the_old_order(self):
        llm = _WideWaveLLM()
        _review(llm, 3, max_workers=1)
        assert (llm.waves, llm.widest) == (4, 1)
        assert llm.order == ['["src/m0.py"]', '["src/m1.py"]', '["src/m2.py"]', "sweep"]

    def test_a_client_that_does_not_opt_in_keeps_the_old_width(self):
        llm = _WaveLLM()
        _review(llm, 7)
        assert llm.widest == MAX_WORKERS

    def test_a_chosen_number_beats_the_backends_own(self):
        llm = _WideWaveLLM()
        _review(llm, 7, max_workers=3)
        assert llm.widest == 3

    def test_the_width_never_changes_the_findings(self):
        findings = {
            f"src/m{i}.py": [{
                "file": f"src/m{i}.py", "line": 2, "severity": "error",
                "confidence": 0.9, "title": f"bug {i}", "body": "b",
            }] for i in range(6)
        }
        rows = [
            _finding_rows(_review(_WideWaveLLM(findings), 6, max_workers=w)) for w in (None, 1)
        ]
        assert rows[0] == rows[1]
        assert len(rows[0]) == 6


class TestSweepBesideTheChunks:
    def test_the_sweeps_outcome_is_logged_after_every_chunks(self, caplog, monkeypatch):
        gate = threading.Event()
        real = orchestrator._run_sweep

        def sweep(*args, **kwargs):
            try:
                return real(*args, **kwargs)
            finally:
                gate.set()

        class _SlowChunks(FakeLLM):
            def invoke(self, system, user, **kwargs):
                if system != "sweep":
                    assert gate.wait(10)
                return super().invoke(system, user, **kwargs)

        monkeypatch.setattr(orchestrator, "_run_sweep", sweep)
        with caplog.at_level(logging.INFO, logger="prxref"):
            _review(_SlowChunks(), 3, max_workers=4)
        done = [r.getMessage() for r in caplog.records if " findings in " in r.getMessage()]
        assert len(done) == 4
        assert done[-1].startswith("[sweep] ")

    def test_a_crash_outside_the_sweeps_own_guard_still_fails_the_review(self, monkeypatch):
        def crash(*args, **kwargs):
            raise RuntimeError("digest broke")

        monkeypatch.setattr(systemic, "build_digest", crash)
        with pytest.raises(RuntimeError, match="digest broke"):
            _review(FakeLLM(), 2)

    def test_an_interrupt_starts_no_queued_call(self, monkeypatch):
        llm = FakeLLM()
        ran: list[int] = []

        def worker(index, *args, **kwargs):
            ran.append(index)
            if index == 1:
                raise KeyboardInterrupt
            time.sleep(0.2)
            return {}

        monkeypatch.setattr(orchestrator, "_run_worker", worker)
        with pytest.raises(KeyboardInterrupt):
            orchestrator._run_workers(
                llm, [[SimpleNamespace(path=f"m{i}.py")] for i in range(6)],
                FakeForge().pr, max_workers=1,
                sweep=lambda: llm.invoke("sweep", "[]"),
            )
        assert len(ran) < 6
        assert llm.calls == 0

    def test_a_finished_sweep_is_closed_in_the_trace_while_a_chunk_still_runs(self, tmp_path):
        trace = tmp_path / "trace.jsonl"
        seen: list[bool] = []

        class _StuckChunk(FakeLLM):
            def invoke(self, system, user, **kwargs):
                if system != "sweep":
                    until = time.monotonic() + 10
                    while time.monotonic() < until and not _closed(trace):
                        time.sleep(0.01)
                    seen.append(_closed(trace))
                return super().invoke(system, user, **kwargs)

        _review(_StuckChunk(), 1, trace_file=str(trace))
        assert seen == [True]


def _closed(trace) -> bool:
    lines = trace.read_text(encoding="utf-8").splitlines() if trace.exists() else []
    return any('"sweep"' in line and '"ok"' in line for line in lines)


class _Provider:
    """A model API that refuses with ``status`` while more than ``allowed`` calls are open."""

    def __init__(self, allowed: int, status: int = 429, hold: int = 0):
        self.allowed, self.status = allowed, status
        self.lock = threading.Lock()
        self.full = threading.Barrier(hold, timeout=10) if hold else None
        self.open = 0
        self.models: list[str] = []

    def post(self, url, json=None, headers=None, timeout=None, stream=None):
        with self.lock:
            self.open += 1
            self.models.append(json["model"])
            refuse = self.open > self.allowed
            first_wave = self.full is not None and len(self.models) <= self.full.parties
        if first_wave:
            self.full.wait()
        time.sleep(0.02)
        with self.lock:
            self.open -= 1
        return _streamable(_resp(status_code=self.status if refuse else 200, model=json["model"]))


def _api_client(provider, models=("m1", "m2")):
    return OpenAICompatClient(
        base_url="https://llm.test/v1", api_key="k", models=list(models), session=provider,
    )


def _burst(client, calls):
    models: list = [None] * calls

    def one(i):
        try:
            models[i] = client.invoke("s", "u").model
        except LLMError as e:
            models[i] = e

    threads = [threading.Thread(target=one, args=(i,)) for i in range(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    return models


class TestBackingOff:
    @pytest.fixture(autouse=True)
    def _pauses(self, monkeypatch):
        self.pauses: list[float] = []
        real = time.sleep
        monkeypatch.setattr(llm_backends, "time", SimpleNamespace(
            **{k: getattr(time, k) for k in ("monotonic", "perf_counter", "time")},
            sleep=lambda s: (self.pauses.append(s), real(0.01))[0],
        ))

    @pytest.mark.parametrize("status", [429, 529])
    def test_a_throttled_wide_review_narrows_and_keeps_its_model(self, status, caplog):
        provider = _Provider(MAX_WORKERS, status, hold=AUTO_PARALLEL_CALLS)
        client, width = _api_client(provider).auto_parallel(MAX_WORKERS)
        with caplog.at_level(logging.INFO, logger="prxref"):
            models = _burst(client, width)
        assert models == ["m1"] * width
        assert set(provider.models) == {"m1"}
        assert len([r for r in caplog.records if "sending again" in r.getMessage()]) >= 1
        said = [r for r in caplog.records if "too many requests: at most 4" in r.getMessage()]
        assert len(said) == 1

    def test_a_throttle_at_the_old_width_goes_straight_to_the_next_model(self):
        class _FirstModelFull:
            models: list[str] = []

            def post(self, url, json=None, **kwargs):
                self.models.append(json["model"])
                return _streamable(_resp(
                    status_code=429 if json["model"] == "m1" else 200, model=json["model"],
                ))

        provider = _FirstModelFull()
        client, _ = _api_client(provider).auto_parallel(MAX_WORKERS)
        assert client.invoke("s", "u").model == "m2"
        assert provider.models == ["m1", "m2"]
        assert self.pauses == []

    def test_a_refused_call_is_sent_again_only_once(self):
        provider = _Provider(0, hold=AUTO_PARALLEL_CALLS)
        client, width = _api_client(provider, models=("m1",)).auto_parallel(MAX_WORKERS)
        models = _burst(client, width)
        assert all(isinstance(m, LLMError) for m in models)
        assert len(provider.models) == 2 * width

    def test_the_pause_is_not_counted_as_model_time(self, monkeypatch):
        monkeypatch.setattr(llm_backends, "_throttle_pause", lambda resp: 0.6)
        monkeypatch.setattr(llm_backends, "time", time)
        provider = _Provider(MAX_WORKERS, hold=AUTO_PARALLEL_CALLS)
        client, width = _api_client(provider).auto_parallel(MAX_WORKERS)
        results: list = []
        threads = [
            threading.Thread(target=lambda: results.append(client.invoke("s", "u")))
            for _ in range(width)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(provider.models) > width
        assert max(r.elapsed_ms for r in results) < 600

    def test_the_client_itself_never_narrows(self):
        client = _api_client(_Provider(99))
        first, _ = client.auto_parallel(MAX_WORKERS)
        assert client._gate is None
        assert client.auto_parallel(MAX_WORKERS)[0]._gate is not first._gate
        assert first._unavailable is client._unavailable

    @pytest.mark.parametrize("header,expected", [
        (None, 1.0), ("7", 7.0), ("0", 0.0), ("900", 60.0),
        ("-3", 1.0), ("nan", 1.0), ("Wed, 21 Oct 2026 07:28:00 GMT", 1.0),
    ])
    def test_the_pause_follows_retry_after_within_bounds(self, header, expected):
        headers = {} if header is None else {"Retry-After": header}
        assert llm_backends._throttle_pause(SimpleNamespace(headers=headers)) == expected
