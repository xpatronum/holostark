"""Exercise the single-worker Voice Lab queue without loading an audio model."""
import asyncio
import json
import threading
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from src.tts.voice_lab import GenerateRequest, SpeechRequest, create_lab


class BlockingEngine:
    def __init__(self, settings, checkpoints):
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def load(self, checkpoint):
        return 0

    def generate(self, checkpoint, text, path, request):
        self.calls.append(text)
        self.started.set()
        assert self.release.wait(5)
        return dict(audio_seconds=1, synthesis_seconds=.1, rtf=.1)

    def close(self):
        pass


def lab(tmp_path):
    settings = SimpleNamespace(inline_tags=True, output=tmp_path, checkpoint_header="X-Reference",
                               resolve_speech=lambda *args: "ref")

    def discover(settings):
        return {"ref": {"metadata": {"speaker": "s"}}}, "ref", {}

    return create_lab(lambda: settings, BlockingEngine, discover, "Offline")


def test_cancel_waiting_wav_recovers_all_slots_and_persists(tmp_path):
    async def run():
        app = lab(tmp_path)
        async with app.router.lifespan_context(app):
            manager = app.state.manager
            engine = manager.engine
            speech = next(r.endpoint for r in app.routes if r.path == "/v1/audio/speech")
            first = asyncio.create_task(speech(SpeechRequest(input="First")))
            queued = []
            try:
                assert await asyncio.to_thread(engine.started.wait, 2)
                for _ in range(3):
                    queued.append(asyncio.create_task(speech(SpeechRequest(input="Skip"))))
                await asyncio.sleep(0)
                with pytest.raises(HTTPException) as full:
                    manager.submit(GenerateRequest(text="Overflow", analyze=False))
                assert full.value.status_code == 429

                for task in [first, *queued]:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                # An already running render still owns its slot until the worker exits.
                assert [row["status"] for row in manager.jobs.values()] == ["running"] + ["cancelled"] * 3
                assert len(manager.futures) == 1
                replacements = [manager.submit(GenerateRequest(text="Next", analyze=False)) for _ in range(3)]
                with pytest.raises(HTTPException) as full:
                    manager.submit(GenerateRequest(text="Overflow", analyze=False))
                assert full.value.status_code == 429
            finally:
                engine.release.set()
                await asyncio.gather(first, *queued, return_exceptions=True)

            await asyncio.wrap_future(manager.futures[replacements[-1]["id"]])
            assert engine.calls == ["First", "Next", "Next", "Next"]
            assert not manager.futures
            assert manager.futures[replacements[0]["id"]].done()
            assert not manager.futures
            saved = {key: row["status"] for key, row in manager.jobs.items()}
            assert list(saved.values()).count("done") == 4

            # A fast worker may finish before the request begins awaiting its result.
            response = await speech(SpeechRequest(input="Fast"))
            assert manager.get(response.headers["X-Job-ID"])["status"] == "done"
            assert not manager.futures

        async with app.router.lifespan_context(app):
            for job_id, status in saved.items():
                assert app.state.manager.get(job_id)["status"] == status

    asyncio.run(run())


@pytest.mark.parametrize("status", ["queued", "running"])
def test_restart_persists_interrupted_jobs(tmp_path, status):
    async def run():
        job_id = "a" * 32
        path = tmp_path / (job_id + ".json")
        path.write_text(json.dumps(dict(id=job_id, status=status, results=[])), encoding="utf-8")
        app = lab(tmp_path)
        async with app.router.lifespan_context(app):
            manager = app.state.manager
            assert manager.get(job_id)["status"] == "interrupted"
            assert json.loads(path.read_text(encoding="utf-8"))["status"] == "interrupted"
            assert not manager.futures

    asyncio.run(run())


def test_worker_failure_releases_slot_without_exposing_internal_error(tmp_path, monkeypatch):
    def crash(*args):
        raise ValueError("private worker detail")

    async def run():
        app = lab(tmp_path)
        async with app.router.lifespan_context(app):
            manager = app.state.manager
            monkeypatch.setattr(manager, "run", crash)
            with pytest.raises(HTTPException) as failure:
                await manager.render(GenerateRequest(text="Fail", analyze=False))
            assert failure.value.status_code == 500
            assert "private worker detail" not in failure.value.detail
            await asyncio.wrap_future(manager.pool.submit(lambda: None))
            job, = manager.jobs.values()
            assert job["status"] == "failed"
            assert not manager.futures
            saved = json.loads((tmp_path / (job["id"] + ".json")).read_text(encoding="utf-8"))
            assert saved["status"] == "failed"

        with pytest.raises(HTTPException) as unavailable:
            manager.submit(GenerateRequest(text="Closed", analyze=False))
        assert unavailable.value.status_code == 503
        assert len(manager.jobs) == 1

    asyncio.run(run())


def test_shutdown_cancels_waiting_jobs_and_finishes_current_render(tmp_path):
    async def run():
        app = lab(tmp_path)
        async with app.router.lifespan_context(app):
            manager = app.state.manager
            first = manager.submit(GenerateRequest(text="First", analyze=False))
            try:
                assert await asyncio.to_thread(manager.engine.started.wait, 2)
                waiting = manager.submit(GenerateRequest(text="Skip", analyze=False))
                pending = manager.futures[waiting["id"]]
                # Release the worker as soon as executor shutdown cancels its backlog.
                pending.add_done_callback(lambda _: manager.engine.release.set())
            except BaseException:
                manager.engine.release.set()
                raise
        assert manager.engine.calls == ["First"]
        assert manager.get(first["id"])["status"] == "done"
        assert manager.get(waiting["id"])["status"] == "cancelled"
        assert pending.cancelled() and not manager.futures

    asyncio.run(run())


def test_http_disconnect_releases_queued_wav_only(tmp_path):
    async def run():
        app = lab(tmp_path)
        async with app.router.lifespan_context(app):
            manager = app.state.manager
            manager.submit(GenerateRequest(text="Background", analyze=False))
            try:
                assert await asyncio.to_thread(manager.engine.started.wait, 2)
                body = json.dumps({"input": "Skip"}).encode()
                frames = iter([{"type": "http.request", "body": body}, {"type": "http.disconnect"}])
                sent = []

                async def receive():
                    return next(frames)

                async def send(frame):
                    sent.append(frame)

                scope = dict(type="http", method="POST", scheme="http", path="/v1/audio/speech",
                             headers=[(b"content-type", b"application/json")], query_string=b"")
                await asyncio.wait_for(app(scope, receive, send), 2)
                assert sent[0]["status"] == 499
                assert [job["status"] for job in manager.jobs.values()] == ["running", "cancelled"]
                assert len(manager.futures) == 1
            finally:
                manager.engine.release.set()
        assert manager.engine.calls == ["Background"]

    asyncio.run(run())
