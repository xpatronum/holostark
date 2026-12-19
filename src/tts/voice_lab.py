"""Voice Lab queue, history, ratings and reference comparison API."""

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from importlib.util import find_spec
import json
import logging
from pathlib import Path
import re
from threading import RLock
import time
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.holostark.launcher.platform import ROOT as PROJECT_ROOT
from src.tts.evaluation import aggregate, error_rates
from src.tts.mask import IVoiceEngine
from src.tts.pauses import parse_pauses

LOGGER = logging.getLogger(__name__)


def validate_text(text: str) -> str:
    if not text.strip() or "<|" in text or "<custom_token_" in text:
        raise ValueError("Введите текст без управляющих токенов модели")
    return text.strip()


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(default=None, max_length=600)
    prompt_ids: list[str] = Field(default_factory=list, max_length=24)
    checkpoints: list[str] = Field(default_factory=list, max_length=10)
    seed: int = Field(default=3407, ge=0, le=2**31 - 1)
    temperature: float = Field(default=0.9, ge=0.1, le=1.5)
    max_tokens: int = Field(default=512, ge=32, le=1024)
    analyze: bool = True
    instruct: str = Field(default="", max_length=600)

    @field_validator("instruct")
    @classmethod
    def valid_instruct(cls, value):
        return validate_text(value) if value.strip() else ""

    @field_validator("text")
    @classmethod
    def valid_text(cls, value):
        if value is not None:
            value = validate_text(value)
        return value


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=600)
    model: str | None = None
    voice: str | None = None
    response_format: Literal["wav"] = "wav"
    seed: int = Field(default=3407, ge=0, le=2**31 - 1)
    max_tokens: int = Field(default=512, ge=32, le=1024)
    instruct: str = Field(default="", max_length=600)


class RatingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    index: int = Field(ge=0)
    naturalness: int = Field(ge=1, le=5)
    similarity: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=1000)


def evaluation_prompts(dataset, language):
    prompts = {}
    manifest = dataset / "validation.jsonl"
    if manifest.is_file():
        for index, line in enumerate(manifest.read_text(encoding="utf-8").splitlines()):
            if not line.strip():
                continue
            row = json.loads(line)
            audio = (dataset / row["audio"]).resolve()
            if not audio.is_relative_to(dataset.resolve()) or not audio.is_file() or audio.suffix.lower() != ".wav":
                raise ValueError("Validation audio must exist within the configured dataset directory")
            key = f"validation-{index:02d}"
            prompts[key] = {"id": key, "text": row["text"], "source": "validation", "path": audio,
                            "reference_url": f"/api/references/{key}"}
    novel = [
        "Добрый вечер, сэр. Все системы работают штатно и готовы к вашим указаниям.",
        "Температура в лаборатории двадцать два градуса. Следующая встреча начнётся через пятнадцать минут.",
        "Я закончил проверку полётных систем. Оборудование работает в штатном режиме.",
    ] if language == 'russian' else [
        "Good evening, sir. All systems are operational and ready for your instructions.",
        "The laboratory temperature is twenty two degrees. Your next meeting begins in fifteen minutes.",
        "I have finished checking the flight systems. Everything appears to be in perfect working order.",
    ]
    for index, text in enumerate(novel):
        key = f"novel-{index + 1}"
        prompts[key] = {"id": key, "text": text, "source": "novel", "reference_url": None}
    return prompts


class _JobFutures(dict[str, Future]):
    """Retain active handles only. Older callers can still wait by historical job ID."""

    def __init__(self, jobs):
        super().__init__()
        self.jobs = jobs

    def __missing__(self, job_id):
        status = self.jobs[job_id]["status"]
        if status in {"queued", "running"}:
            raise KeyError(job_id)
        finished = Future()
        if status == "cancelled":
            finished.cancel()
        else:
            finished.set_result(None)
        return finished


class JobManager:
    def __init__(self, settings, engine_factory, discover):
        self.settings = settings
        self.checkpoints, self.default, self.prompts = discover(settings)
        self.settings.output.mkdir(parents=True, exist_ok=True)
        self.engine: IVoiceEngine = engine_factory(settings, self.checkpoints)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tts-inference")
        self.lock = RLock()
        self._closed = False
        self.jobs, self.ratings = {}, {}
        self.futures = _JobFutures(self.jobs)
        for path in sorted(settings.output.glob("*.json")):
            if not re.fullmatch(r"[0-9a-f]{32}", path.stem):
                continue
            row = json.loads(path.read_text(encoding="utf-8"))
            if row["id"] != path.stem:
                raise ValueError("Voice Lab job ID does not match its filename")
            if row["status"] in {"queued", "running"}:
                row.update(status="interrupted", stage="finished", message="Service restarted before completion")
                self.save(row)
            self.jobs[row["id"]] = row
        ratings = settings.output / "ratings.jsonl"
        if ratings.is_file():
            for line in ratings.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                self.ratings[(row["job_id"], row["index"])] = row

    def save(self, job):
        target = self.settings.output / f"{job['id']}.json"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(target)

    def submit(self, request):
        job_id, _ = self._enqueue(request)
        return self.get(job_id)

    def close(self):
        # A cancelled future's callback also takes this lock. Release it
        # before asking the executor to cancel pending work and drain.
        with self.lock:
            self._closed = True
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.engine.close()

    async def render(self, request):
        job_id, future = self._enqueue(request)
        # wrap_future forwards cancellation to queued work. A running render
        # retains its slot until the executor completes it.
        try:
            await asyncio.wrap_future(future)
        except Exception as exc:
            raise HTTPException(500, "Voice Lab job failed") from exc
        return self.get(job_id)

    def _enqueue(self, request) -> tuple[str, Future]:
        checkpoints = request.checkpoints or [self.default]
        if len(set(checkpoints)) != len(checkpoints) or any(c not in self.checkpoints for c in checkpoints):
            raise ValueError("Unknown or repeated checkpoint or reference")
        if request.instruct and any(not self.checkpoints[c]["metadata"]["supports_instruct"] for c in checkpoints):
            raise ValueError("This model does not accept a separate style instruction")
        if bool(request.text) == bool(request.prompt_ids):
            raise ValueError("Provide either text or prompt_ids")
        if len(set(request.prompt_ids)) != len(request.prompt_ids):
            raise ValueError("Repeated prompt IDs")
        if any(key not in self.prompts for key in request.prompt_ids):
            raise ValueError("Unknown prompt ID")
        prompts = [self.prompts[key] for key in request.prompt_ids] if request.prompt_ids else [
            {"id": "custom", "text": request.text, "source": "custom", "reference_url": None}]
        prompts = [dict(p) for p in prompts]
        for prompt in prompts:
            spoken = parse_pauses(validate_text(prompt['text']), inline_tags=self.settings.inline_tags).spoken_text
            prompt['spoken_text'] = spoken
            error_rates(spoken, spoken)
        with self.lock:
            if self._closed:
                raise HTTPException(503, "Inference queue unavailable")
            if len(self.futures) >= 4:
                raise HTTPException(429, "Inference queue is full; wait for an existing job")
            job_id = uuid4().hex
            job = {"id": job_id, "status": "queued", "created_at": datetime.now(timezone.utc).isoformat(),
                "request": request.model_dump(), "total": len(checkpoints) * len(prompts), "completed": 0,
                "results": [], "summary": [], "message": "В очереди"}
            self.save(job)
            self.jobs[job_id] = job
            try:
                future = self.pool.submit(self.run, job_id, checkpoints, prompts, request)
            except RuntimeError as exc:
                job.update(status="failed", stage="finished", message="Очередь синтеза недоступна")
                self.save(job)
                raise HTTPException(503, "Inference queue unavailable") from exc
            self.futures[job_id] = future
            future.add_done_callback(lambda completed: self._settle(job_id, completed))
            return job_id, future

    def _settle(self, job_id, future):
        with self.lock:
            self.futures.pop(job_id)
            job = self.jobs[job_id]
            if future.cancelled():
                job.update(status="cancelled", stage="finished", message="Отменено до начала синтеза")
            elif future.exception() is not None:
                job.update(status="failed", stage="finished", message="Не удалось завершить задание")
            else:
                return
            self.save(job)

    def run(self, job_id, checkpoints, prompts, request):
        job = self.jobs[job_id]
        started = time.perf_counter()
        with self.lock:
            job["status"] = "running"
            self.save(job)
        for checkpoint in checkpoints:
            for prompt in prompts:
                index = len(job["results"])
                with self.lock:
                    job["stage"] = "synthesizing"
                    job["message"] = f"Синтез речи · {checkpoint} · {index + 1}/{job['total']}"
                    self.save(job)
                filename = f"{job_id}-{index}.wav"
                result = {"index": index, "checkpoint": checkpoint, "prompt_id": prompt["id"],
                          "text": prompt["text"], "reference_url": prompt.get("reference_url"),
                          "prompt_source": prompt["source"], "seed": request.seed,
                          "temperature": request.temperature, "max_tokens": request.max_tokens,
                          "instruct": request.instruct}
                result['spoken_text'] = prompt['spoken_text']
                metadata = self.checkpoints[checkpoint]["metadata"]
                if "reference_url" in metadata:
                    result.update(voice_reference_url=metadata["reference_url"],
                                  voice_reference_text=metadata["reference_text"],
                                  model=self.settings.model_id)
                try:
                    result.update(self.engine.generate(checkpoint, prompt["text"], self.settings.output / filename, request))
                    result.update(audio_url=f"/api/audio/{job_id}/{index}", filename=filename)
                    result["analysis_status"] = "pending" if request.analyze else "skipped"
                except Exception as error:
                    LOGGER.exception("Synthesis failed for %s", checkpoint)
                    result["error"] = str(error)
                with self.lock:
                    job["results"].append(result)
                    # Publish the completed WAV before loading/running Whisper.
                    self.save(job)
                if request.analyze and not result.get("error"):
                    with self.lock:
                        job["stage"] = "analyzing"
                        job["message"] = f"Голос готов · проверка текста Whisper · {index + 1}/{job['total']}"
                        result["analysis_status"] = "running"
                        self.save(job)
                    try:
                        analysis = self.engine.analyze(self.settings.output / filename, result["spoken_text"])
                        with self.lock:
                            result.update(analysis, analysis_status="done")
                    except Exception as error:
                        LOGGER.exception("ASR evaluation failed")
                        with self.lock:
                            result.update(analysis_error=str(error), analysis_status="failed")
                with self.lock:
                    job["completed"] = index + 1
                    job["summary"] = aggregate(job["results"])
                    self.save(job)
        with self.lock:
            failures = sum(bool(r.get("error")) for r in job["results"])
            job["status"] = "failed" if failures == job["total"] else "partial" if failures else "done"
            job["stage"] = "finished"
            job["message"] = "Готово" if not failures else f"Ошибок: {failures}"
            job["elapsed_seconds"] = time.perf_counter() - started
            self.save(job)

    def get(self, job_id):
        with self.lock:
            if job_id not in self.jobs:
                raise HTTPException(404, "Unknown job")
            job = json.loads(json.dumps(self.jobs[job_id]))
            for result in job["results"]:
                result["rating"] = self.ratings.get((job_id, result["index"]))
            return job

    def rate(self, rating):
        job = self.get(rating.job_id)
        if rating.index >= len(job["results"]) or job["results"][rating.index].get("error"):
            raise HTTPException(404, "No generated audio for this result")
        row = {**rating.model_dump(), "created_at": datetime.now(timezone.utc).isoformat()}
        with self.lock:
            with (self.settings.output / "ratings.jsonl").open("a", encoding="utf-8") as target:
                target.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.ratings[(rating.job_id, rating.index)] = row
        return row


async def _render_wav(manager: JobManager, data: GenerateRequest, connection: Request | None):
    """A disconnected WAV client relinquishes queued work. Background jobs are independent."""
    if connection is None:
        return await manager.render(data)

    async def disconnected():
        while (await connection.receive())["type"] != "http.disconnect":
            continue

    render = asyncio.create_task(manager.render(data))
    watcher = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((render, watcher), return_when=asyncio.FIRST_COMPLETED)
        if render in done:
            return render.result()
        raise HTTPException(499, "Client disconnected")
    finally:
        for task in (render, watcher):
            if not task.done():
                task.cancel()
        await asyncio.gather(render, watcher, return_exceptions=True)


def create_lab(settings_factory, engine_factory, discover, title):
    @asynccontextmanager
    async def lifespan(app):
        manager = JobManager(settings_factory(), engine_factory, discover)
        app.state.manager = manager
        try:
            await asyncio.wrap_future(manager.pool.submit(manager.engine.load, manager.default))
            yield
        finally:
            await asyncio.to_thread(manager.close)

    app = FastAPI(title=title, version="1.0", lifespan=lifespan)

    @app.get("/")
    def ui():
        return FileResponse(Path(__file__).parent / "ui" / "voice_lab.html", media_type="text/html", headers={'Cache-Control': 'no-cache'})

    @app.get("/health")
    def health():
        manager = app.state.manager
        return {"status": "ready", "loaded_checkpoint": manager.engine.loaded, "default_checkpoint": manager.default,
                "device": manager.settings.device}

    @app.get("/api/config")
    def config():
        manager = app.state.manager
        checkpoints = [{"id": row["id"], **row["metadata"]} for row in manager.checkpoints.values()]
        prompts = [{k: v for k, v in row.items() if k != "path"} for row in manager.prompts.values()]
        return {"checkpoints": checkpoints, "default_checkpoint": manager.default, "prompts": prompts,
                "asr_available": ((manager.settings.asr_path / "model.bin").is_file()
                                  and all(find_spec(name) for name in ("faster_whisper", "scipy"))),
                "asr_model": manager.settings.asr_model,
                "model_size": manager.checkpoints[manager.default]['metadata']['model_size'],
                "supports_instruct": manager.checkpoints[manager.default]['metadata']['supports_instruct'],
                "supports_stress_marks": manager.checkpoints[manager.default]['metadata']['supports_stress_marks'],
                "language": manager.checkpoints[manager.default]['metadata'].get('language','english'),
                "voice": manager.checkpoints[manager.default]['metadata']['speaker'], "sample_rate": manager.settings.sample_rate,
                "model_id": manager.settings.model_id, "inline_tags": manager.settings.inline_tags}

    @app.post("/api/generate", status_code=202)
    def generate(request: GenerateRequest):
        try:
            return app.state.manager.submit(request)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

    @app.get("/api/jobs")
    def jobs():
        manager = app.state.manager
        with manager.lock:
            rows = sorted(manager.jobs.values(), key=lambda row: row["created_at"], reverse=True)[:30]
            return [{k: row[k] for k in ("id", "status", "created_at", "total", "completed", "summary")} for row in rows]

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        return app.state.manager.get(job_id)

    @app.get("/api/audio/{job_id}/{index}")
    def audio(job_id: str, index: int):
        job = app.state.manager.get(job_id)
        if index < 0 or index >= len(job["results"]) or not job["results"][index].get("filename"):
            raise HTTPException(404, "Audio is not ready")
        filename = job["results"][index]["filename"]
        return FileResponse(app.state.manager.settings.output / filename, media_type="audio/wav", filename=filename)

    @app.get("/api/references/{prompt_id}")
    def reference(prompt_id: str):
        manager = app.state.manager
        prompt = manager.prompts.get(prompt_id)
        if not prompt and prompt_id in manager.checkpoints:
            entry = manager.checkpoints[prompt_id]
            if entry["metadata"].get("reference_url"):
                prompt = entry
        if not prompt or not prompt.get("path"):
            raise HTTPException(404, "No reference audio for this prompt")
        return FileResponse(prompt["path"], media_type="audio/wav")

    @app.post("/api/ratings")
    def rating(request: RatingRequest):
        return app.state.manager.rate(request)

    @app.post("/v1/audio/speech")
    async def speech(request: SpeechRequest, connection: Request = None):
        manager = app.state.manager
        voice = manager.checkpoints[manager.default]['metadata']['speaker']
        checkpoint = manager.settings.resolve_speech(request, voice, manager.default)
        try:
            data = GenerateRequest(text=request.input, checkpoints=[checkpoint], seed=request.seed,
                                   max_tokens=request.max_tokens, analyze=False, instruct=request.instruct)
            job = await _render_wav(manager, data, connection)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        result = job["results"][0]
        if result.get("error"):
            raise HTTPException(502, result["error"])
        return FileResponse(manager.settings.output / result["filename"], media_type="audio/wav",
            headers={manager.settings.checkpoint_header: checkpoint, "X-Audio-Seconds": str(result["audio_seconds"]),
                     "X-Synthesis-Seconds": str(result["synthesis_seconds"]), "X-RTF": str(result["rtf"]),
                     "X-Job-ID": job["id"]})

    return app
