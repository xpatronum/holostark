"""Probe optional Python backends without importing models or native libraries."""

from importlib.util import find_spec

# These are import names. Distribution names and versions live in pyproject.toml.
FEATURES = {
    "mic": ("numpy", "torch", "torchaudio", "onnxruntime"),
    "capture": ("pyaudiowpatch", "soxr"),
}


def missing(feature: str) -> list[str]:
    return [name for name in FEATURES[feature] if find_spec(name) is None]
