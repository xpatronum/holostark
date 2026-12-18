"""Explicit silence markers for synthesis; markers never reach the TTS model."""

from dataclasses import dataclass
import re

MARKER = re.compile(r"\[pause\s*=\s*([0-9]+)\s*\]", re.IGNORECASE)
MAX_PAUSES = 8
MAX_PAUSE_MS = 5000
MAX_TOTAL_MS = 15000


@dataclass(frozen=True)
class SpeechPlan:
    parts: tuple[str | int, ...]
    spoken_text: str


def parse_pauses(text: str, *, inline_tags: bool = False) -> SpeechPlan:
    """Return speech strings and integer pause durations in milliseconds."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Введите текст для озвучивания")
    remaining = MARKER.sub("", text).lower()
    if inline_tags:
        remaining = remaining.replace("[pause]", "")
    if "[pause" in remaining:
        raise ValueError("Формат паузы: [pause=500], длительность в миллисекундах")
    if re.search(r"<\s*break\b", text, re.IGNORECASE):
        raise ValueError("Для паузы используйте [pause=500]; SSML здесь не поддерживается")
    parts, spoken = [], []
    end = count = total = 0

    def speech(value):
        value = value.strip()
        if value:
            transcript = value
            if inline_tags:
                # Drama 3 consumes inline performance directions. Whisper should only score words.
                transcript = re.sub(r"\[[^\[\]\n]+\]", " ", value)
                if "[" in transcript or "]" in transcript:
                    raise ValueError("Проверьте квадратные скобки в тегах подачи")
                transcript = " ".join(transcript.split())
            if not any(ch.isalnum() for ch in transcript):
                raise ValueError("Каждый речевой фрагмент между паузами должен содержать слова")
            parts.append(value)
            spoken.append(transcript)

    for match in MARKER.finditer(text):
        speech(text[end:match.start()])
        milliseconds = int(match[1])
        count += 1
        total += milliseconds
        if not 50 <= milliseconds <= MAX_PAUSE_MS:
            raise ValueError("Одна пауза должна быть от 50 до 5000 мс")
        if count > MAX_PAUSES or total > MAX_TOTAL_MS:
            raise ValueError("Допустимо до 8 пауз общей длительностью не более 15000 мс")
        parts.append(milliseconds)
        end = match.end()
    speech(text[end:])
    if not spoken:
        raise ValueError("Помимо пауз нужен текст для озвучивания")
    return SpeechPlan(tuple(parts), " ".join(spoken))


def render_pauses(text, synthesize, *, inline_tags: bool = False):
    """Synthesize each speech part, then insert exact zero samples, without trimming speech.

    Returned pause ranges describe added silence. Natural model-generated silence
    at the edges is preserved, so the audible gap can exceed the requested value.
    """
    import numpy as np

    plan = parse_pauses(text, inline_tags=inline_tags)
    rendered = []
    sample_rate = None
    for part in plan.parts:
        if isinstance(part, int):
            rendered.append(part)
            continue
        wave, rate = synthesize(part)
        wave = np.asarray(wave, dtype=np.float32)
        if wave.ndim != 1 or not wave.size or not np.isfinite(wave).all():
            raise ValueError("TTS returned empty, nonfinite or non-mono audio")
        if not isinstance(rate, (int, np.integer)) or rate <= 0:
            raise ValueError("Invalid synthesis sample rate")
        if sample_rate is not None and rate != sample_rate:
            raise ValueError("Speech fragments have different sample rates")
        sample_rate = int(rate)
        rendered.append(wave)
    pieces, pauses = [], []
    offset = 0
    for part in rendered:
        if isinstance(part, int):
            size = round(sample_rate * part / 1000)
            pauses.append({"start_sample": offset, "end_sample": offset + size,
                           "duration_ms": part, "start_seconds": offset / sample_rate,
                           "end_seconds": (offset + size) / sample_rate})
            part = np.zeros(size, dtype=np.float32)
        pieces.append(part)
        offset += len(part)
    return np.concatenate(pieces), sample_rate, pauses
