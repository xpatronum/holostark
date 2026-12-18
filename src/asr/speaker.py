"""CPU WeSpeaker encoder for the microphone's mono 16 kHz signal."""

import hashlib
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from .mask import Samples

ENCODER_SHA256 = "7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068"


class SpeakerEncoder:
    """WeSpeaker ResNet34-LM, mean-centered Kaldi filterbanks, L2 unit vectors."""

    def __init__(self, path: Path):
        import onnxruntime as rt

        if hashlib.sha256(path.read_bytes()).hexdigest() != ENCODER_SHA256:
            raise ValueError("Unexpected WeSpeaker checkpoint")
        opts = rt.SessionOptions()
        opts.intra_op_num_threads = 3
        self.session = rt.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])

    def __call__(self, samples: Samples) -> NDArray[np.float32]:
        import torch
        from torchaudio.compliance.kaldi import fbank

        wave = torch.from_numpy(samples)[None]
        feats = fbank(wave * 32768, num_mel_bins=80, sample_frequency=16000, dither=0.0,
                      frame_length=25, frame_shift=10)
        feats -= feats.mean(dim=0)
        embedding = self.session.run(["embs"], {"feats": feats[None].numpy()})[0][0]
        norm = np.linalg.norm(embedding)
        if not np.isfinite(norm) or norm < 1e-8:
            raise ValueError("Unusable speaker embedding")
        return embedding / norm
