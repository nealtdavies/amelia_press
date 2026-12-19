"""Provider registry."""

from __future__ import annotations

from pathlib import Path

from .base import ProviderSet
from .mock import (MockArtworkProvider, MockFactCheckProvider, MockLocationProvider,
                   MockLogoProvider, MockMusicProvider, MockSpeechProvider, MockTextProvider)
from .mock import build_mock_set

AVAILABLE = ("mock", "local")


def build_local_set(face_model_dir: Path | None) -> ProviderSet:
    """Self-hosted faces (OpenCV YuNet + SFace); other stages still mocked in v0.2."""
    from .local_faces import LocalFaceProvider, OpenCVFaceBackend

    if face_model_dir is None:
        raise ValueError("Provider set 'local' requires RELEASE_ME_FACE_MODEL_DIR")
    return ProviderSet(
        name="local",
        faces=LocalFaceProvider(OpenCVFaceBackend(face_model_dir)),
        visual=[MockLogoProvider(), MockArtworkProvider(), MockLocationProvider(),
                MockTextProvider()],
        audio=[MockMusicProvider()],
        speech=MockSpeechProvider(),
        facts=MockFactCheckProvider(),
    )


def get_provider_set(name: str, face_model_dir: Path | None = None) -> ProviderSet:
    if name == "mock":
        return build_mock_set()
    if name == "local":
        return build_local_set(face_model_dir)
    raise ValueError(f"Unknown provider set '{name}'. Available: {', '.join(AVAILABLE)}")
