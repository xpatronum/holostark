"""Typed data boundary between the assistant, an ephemeral Python process and Plotly."""
import asyncio
from contextlib import suppress
import json
from typing import Annotated, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .errors import ProviderError


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class AnalysisRequest(_Model):
    code: str = Field(min_length=1, max_length=16000)
    source: str = Field(default="", max_length=300, description="Data source and date, as plain text")


Label = Annotated[str, Field(max_length=180)]
Point = float | Label
Numbers = Annotated[list[float | None], Field(min_length=1, max_length=5000)]


Color = Annotated[str, Field(pattern=r"^(?:#[0-9A-Fa-f]{6}|[a-zA-Z]{3,24}|rgba?\([0-9., ]{5,32}\))$")]


class Style(_Model):
    color: Color | None = None


class Line(Style):
    dash: Literal["solid", "dot", "dash", "longdash", "dashdot", "longdashdot"]


class Series(_Model):
    type: Literal["scatter", "bar"]
    name: Label
    x: list[Point | None]
    y: Numbers
    mode: Literal["lines", "lines+markers", "markers", "markers+lines"] | None = None
    line: Line | None = None
    marker: Style | None = None

    @model_validator(mode="after")
    def check_points(self):
        if len(self.x) != len(self.y) or not any(y is not None for y in self.y):
            raise ValueError("Missing coordinates")
        return self


class Pie(_Model):
    type: Literal["pie"]
    name: Label
    labels: list[Point]
    values: Numbers

    @model_validator(mode="after")
    def check_labels(self):
        if len(self.labels) != len(self.values):
            raise ValueError("Missing labels")
        return self


class Title(_Model):
    text: Label


class Axis(_Model):
    title: Title


class Coordinates(_Model):
    xref: Literal["x", "x domain", "paper"] = "x"
    yref: Literal["y", "y domain", "paper"] = "y"


class Annotation(Coordinates):
    x: Point
    y: Point
    text: Label
    arrowcolor: Color | None = None
    font: Style | None = None


class Shape(Coordinates):
    type: Literal["line", "rect"]
    x0: Point
    x1: Point
    y0: Point
    y1: Point
    fillcolor: Color | None = None
    opacity: float | None = Field(default=None, ge=0, le=1)
    line: Line | None = None


class Layout(_Model):
    title: Title
    xaxis: Axis
    yaxis: Axis
    annotations: list[Annotation] = Field(max_length=16)
    shapes: list[Shape] = Field(default_factory=list, max_length=32)


class Figure(_Model):
    data: list[Series | Pie] = Field(min_length=1, max_length=12)
    layout: Layout


class AnalysisResult(_Model):
    output: str = Field(default="", max_length=3000)
    figure: Figure | None = None
    error: str | None = Field(default=None, max_length=500)


class IPythonRunner(Protocol):
    async def execute(self, code: str, previous: Figure | None) -> AnalysisResult: ...


class DockerPython:
    """One disposable, offline container per call. Never fall back to host Python."""

    limit = 256 * 1024

    def __init__(self, timeout: int):
        self.timeout = timeout
        self.slot = asyncio.Lock()

    async def execute(self, code: str, previous: Figure | None) -> AnalysisResult:
        if self.slot.locked():
            raise ProviderError("Python занят другим расчётом.")
        payload = json.dumps({"code": code, "previous": previous.model_dump(exclude_none=True)
                              if previous else None}, ensure_ascii=False).encode()
        async with self.slot:
            try:
                async with asyncio.timeout(self.timeout):
                    raw = await self._run(payload)
                return AnalysisResult.model_validate_json(raw)
            except TimeoutError:
                raise ProviderError("Расчёт превысил лимит времени.") from None
            except OSError:
                raise ProviderError("Не удалось запустить Docker.") from None
            except ValidationError:
                raise ProviderError("Некорректный результат Python. Проверь данные, тип графика и подписи.") from None

    async def _run(self, payload: bytes) -> bytes:
        name = "holostark-calc-" + uuid4().hex
        proc = await asyncio.create_subprocess_exec(
            "docker", "run", "--rm", "--pull=never", "--name", name, "--network=none",
            "--read-only", "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=32m",
            "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=40", "--memory=512m", "--memory-swap=512m", "--cpus=1",
            "--ulimit=core=0", "--log-driver=none",
            # Do not inject Docker client proxy credentials into the worker.
            *(arg for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY", "NO_PROXY")
              for proxy in (key, key.lower()) for arg in ("--env", proxy + "=")),
            "-i", "holostark-python:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            proc.stdin.write(payload)
            proc.stdin.close()
            data = bytearray()
            while block := await proc.stdout.read(16384):
                data.extend(block)
                if len(data) > self.limit:
                    raise ProviderError("Слишком много данных. Сократи число точек.")
            if await proc.wait():
                raise ProviderError("Проверь Docker, образ holostark-python:1 и лимит памяти.")
            return bytes(data)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.communicate()
                # The CLI may exit without reaping the container on timeout or interruption.
                with suppress(OSError, TimeoutError):
                    remove = await asyncio.create_subprocess_exec(
                        "docker", "rm", "-f", name, stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL)
                    try:
                        await asyncio.wait_for(remove.wait(), 4)
                    finally:
                        if remove.returncode is None:
                            remove.kill()
                            await remove.wait()
