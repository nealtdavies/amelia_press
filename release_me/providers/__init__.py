"""Provider registry."""

from __future__ import annotations

from pathlib import Path

from .base import AudioProvider, ProviderSet
from .mock import (MockArtworkProvider, MockFactCheckProvider, MockLocationProvider,
                   MockLogoProvider, MockMusicProvider, MockSpeechProvider, MockTextProvider)
from .mock import build_mock_set

AVAILABLE = ("mock", "local", "google")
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
    from ..age import OnnxAgeBackend
    from .local_faces import LocalFaceProvider, OpenCVFaceBackend

    if face_model_dir is None:
        raise ValueError("Provider set 'local' requires RELEASE_ME_FACE_MODEL_DIR")
    return ProviderSet(
        name="local",
        faces=LocalFaceProvider(OpenCVFaceBackend(face_model_dir), age=OnnxAgeBackend(face_model_dir)),
        visual=[MockLogoProvider(), MockArtworkProvider(), MockLocationProvider(),
                MockTextProvider()],
        audio=[build_music_provider(music_vendor)],
        speech=MockSpeechProvider(),
        facts=MockFactCheckProvider(),
    )


def build_google_set(face_model_dir: Path | None, music_vendor: str = "mock") -> ProviderSet:
    """Real analysis: faces on our own servers; logos, locations, artwork matching, on-screen text
    and speech through Google Cloud. Nothing here is mocked: a stage with no service connected (music
    with vendor 'mock', fact checking) is absent, and the report says it was not checked."""
    import os

    from .google_api import GoogleApiClient
    from .google_facts import GoogleFactCheckProvider
    from .google_pictures import GooglePictureProvider
    from .google_speech import DEFAULT_LANGUAGE, LANGUAGE_ENV, GoogleSpeechProvider
    from .google_vision import (GoogleLandmarkProvider, GoogleLogoProvider, GoogleTextProvider,
                                GoogleWebProvider, lettering_reader, page_reader, word_reader)
    from ..animals import AnimalCheck
    from ..badges import ClothingBadges, OwlBadgeBackend
    from ..age import OnnxAgeBackend
    from .local_faces import FaceSpotter, LocalFaceProvider, OpenCVFaceBackend

    if face_model_dir is None:
        raise ValueError("Provider set 'google' requires RELEASE_ME_FACE_MODEL_DIR "
                         "(faces are matched on our own servers, never sent to Google)")
    client = GoogleApiClient.from_env()
    picture_model = OwlBadgeBackend(face_model_dir)
    return ProviderSet(
        name="google",
        faces=LocalFaceProvider(OpenCVFaceBackend(face_model_dir), age=OnnxAgeBackend(face_model_dir)),
        visual=[GoogleLogoProvider(client), GoogleWebProvider(client),
                GooglePictureProvider(client, FaceSpotter(face_model_dir)), GoogleLandmarkProvider(client),
                GoogleTextProvider(client)],
        audio=[] if music_vendor == "mock" else [build_music_provider(music_vendor)],
        speech=GoogleSpeechProvider(client, language=os.environ.get(LANGUAGE_ENV, DEFAULT_LANGUAGE)),
        facts=GoogleFactCheckProvider.from_env(),  # None until a Vertex AI key is configured
        badges=ClothingBadges(picture_model, lettering_reader(client)),
        animals=AnimalCheck(picture_model),
        read_page=page_reader(client),
        read_words=word_reader(client),
    )


def get_provider_set(name: str, face_model_dir: Path | None = None,
                     music_vendor: str = "mock") -> ProviderSet:
    if name == "mock":
        return build_mock_set()
    if name == "local":
        return build_local_set(face_model_dir, music_vendor)
    if name == "google":
        return build_google_set(face_model_dir, music_vendor)
    raise ValueError(f"Unknown provider set '{name}'. Available: {', '.join(AVAILABLE)}")
