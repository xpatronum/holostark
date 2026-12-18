"""Model downloads stay separate from the Python dependency resolver."""
from hashlib import file_digest
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from .platform import ROOT

MIC_FILES = {
    "speaker-probe/gigaam-v4-rnnt-q8_0.gguf": (
        "https://huggingface.co/amx-community/GigaAM-v4-GGUF/resolve/"
        "02bb829817f9ae563a8ca8c6b91bb42f62e11524/gigaam-v4-rnnt-q8_0.gguf",
        "14ad051b9e61a732aca2b7de8466553a64a6d6749341f2440cc5afa59c4ebe53",
    ),
    "Wespeaker--resnet34/model.onnx": (
        "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/"
        "f0c48c298fd835726c27956a5d617bad7115627e/voxceleb_resnet34_LM.onnx",
        "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068",
    ),
    "speaker-probe/silero_vad_v6.onnx": (
        "https://raw.githubusercontent.com/SYSTRAN/faster-whisper/v1.2.1/faster_whisper/assets/silero_vad_v6.onnx",
        "4cbf549b8326f60f80f2536d9eefeb450a9abe83365a098031c89719f1be17d2",
    ),
}


def mic_weights() -> None:
    for name, (url, digest) in MIC_FILES.items():
        dest = ROOT / ".models" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            candidate = dest
            if not dest.exists():
                print(f"Downloading {name}", flush=True)
                candidate = Path(tmp) / dest.name
                with urlopen(url, timeout=90) as response, candidate.open("wb") as stream:
                    shutil.copyfileobj(response, stream)
            with candidate.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != digest:
                    raise RuntimeError(f"SHA-256 mismatch for {dest}. The original file was left untouched.")
            if candidate != dest:
                candidate.replace(dest)


def whisper_weights() -> None:
    from huggingface_hub import snapshot_download
    from src.tts.drama3 import Settings

    directory = Path(os.getenv("DRAMA3_ASR_PATH", ROOT / ".models/ASR--faster-whisper-large-v3")).expanduser()
    snapshot_download(repo_id=Settings.asr_model, revision=Settings.asr_revision, local_dir=directory)
