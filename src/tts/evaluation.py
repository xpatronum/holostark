"""Transcript error rates for local TTS comparisons (not perceptual scores)."""

import re
import unicodedata


def distance(reference, hypothesis):
    previous = list(range(len(hypothesis) + 1))
    for i, expected in enumerate(reference, 1):
        current = [i]
        for j, actual in enumerate(hypothesis, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (expected != actual)))
        previous = current
    return previous[-1]


def error_rates(reference: str, hypothesis: str, language: str | None = None) -> dict:
    russian = language == 'russian' or (language is None and bool(re.search('[а-яёА-ЯЁ]', reference)))
    def normalize(value):
        if not russian:
            value = value.replace("%", " percent ")
        # Keep Cyrillic and digits. Numeric spellings remain literal, so WER can
        # include differences such as "5" versus "пять"; do not guess inflections.
        # Acute marks guide synthesis, but ASR transcripts do not carry them.
        # Remove the mark before tokenization so за́мок remains one word.
        value = unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е').replace('\u0301', '')
        return ' '.join(re.findall(r'[^\W_]+', value))
    reference, hypothesis = normalize(reference), normalize(hypothesis)
    words = reference.split()
    characters = reference.replace(" ", "")
    if not words or not characters:
        raise ValueError("Reference must contain words")
    word_errors = distance(words, hypothesis.split())
    character_errors = distance(characters, hypothesis.replace(" ", ""))
    return {"wer": word_errors / len(words), "cer": character_errors / len(characters),
            "word_errors": word_errors, "reference_words": len(words),
            "character_errors": character_errors, "reference_characters": len(characters),
            "normalized_reference": reference, "normalized_hypothesis": hypothesis}


def aggregate(results: list[dict]) -> list[dict]:
    groups = {}
    for result in results:
        if result.get("error"):
            continue
        group = groups.setdefault(result["checkpoint"], {"checkpoint": result["checkpoint"], "samples": 0,
            "audio_seconds": 0, "synthesis_seconds": 0, "word_errors": 0, "reference_words": 0,
            "character_errors": 0, "reference_characters": 0, "scored_samples": 0})
        group["samples"] += 1
        for key in ("audio_seconds", "synthesis_seconds"):
            group[key] += result[key]
        if result.get("quality"):
            group["scored_samples"] += 1
            for key in ("word_errors", "reference_words", "character_errors", "reference_characters"):
                group[key] += result["quality"][key]
    for group in groups.values():
        group["wer"] = group["word_errors"] / group["reference_words"] if group["reference_words"] else None
        group["cer"] = group["character_errors"] / group["reference_characters"] if group["reference_characters"] else None
        group["rtf"] = group["synthesis_seconds"] / group["audio_seconds"] if group["audio_seconds"] else None
    return list(groups.values())
