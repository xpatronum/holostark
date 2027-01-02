"""Compatibility imports for the public holostark.stt interface."""

from holostark.stt import (
    Detection,
    IRecognitionProvider,
    ISpeakerEncoder,
    ISpeakerProfile,
    IWakeDetector,
    ProfileStatus,
    Samples,
    Verification,
)

__all__ = [
    "Detection", "IRecognitionProvider", "ISpeakerEncoder", "ISpeakerProfile",
    "IWakeDetector", "ProfileStatus", "Samples", "Verification",
]
