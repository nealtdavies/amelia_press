"""Provider registry."""

from __future__ import annotations

from pathlib import Path

from .base import AudioProvider, ProviderSet
from .mock import (MockArtworkProvider, MockFactCheckProvider, MockLocationProvider,
                   MockLogoProvider, MockMusicProvider, MockSpeechProvider, MockTextProvider)
from .mock import build_mock_set

AVAILABLE = ("mock", "local")
MUSIC_VENDORS = ("mock", "audd")


def build_music_provider(vendor: str) -> AudioProvider:
    """The music stage for ``vendor``: the mock, or a real recogniser behind MusicProvider."""
    if vendor == "mock":
        return MockMusicProvider()
    if vendor == "audd":
        from ..music import MusicProvider
        from .audd_music import AuddRecogniser

        return MusicProvider(AuddRecogniser.from_env())
    raise ValueError(f"Unknown music vendor '{vendor}'. Available: {', '.join(MUSIC_VENDORS)}")


def build_local_set(face_model_dir: Path | None, music_vendor: str = "mock") -> ProviderSet:
    """Self-hosted faces (OpenCV YuNet + SFace); music per ``music_vendor``; the rest mocked."""
    from .local_faces import LocalFaceProvider, OpenCVFaceBackend

    if face_model_dir is None:
        raise ValueError("Provider set 'local' requires RELEASE_ME_FACE_MODEL_DIR")
    return ProviderSet(
        name="local",
        faces=LocalFaceProvider(OpenCVFaceBackend(face_model_dir)),
        visual=[MockLogoProvider(), MockArtworkProvider(), MockLocationProvider(),
                MockTextProvider()],
        audio=[build_music_provider(music_vendor)],
        speech=MockSpeechProvider(),
        facts=MockFactCheckProvider(),
    )


def get_provider_set(name: str, face_model_dir: Path | None = None,
                     music_vendor: str = "mock") -> ProviderSet:
    if name == "mock":
        return build_mock_set()
    if name == "local":
        return build_local_set(face_model_dir, music_vendor)
    raise ValueError(f"Unknown provider set '{name}'. Available: {', '.join(AVAILABLE)}")
