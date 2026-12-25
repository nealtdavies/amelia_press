"""Provider registry."""

from __future__ import annotations

from pathlib import Path

from .base import AudioProvider, ProviderSet, VisualItemProvider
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
    from .local_faces import FaceSpotter, LocalFaceProvider, OpenCVFaceBackend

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
        find_faces=FaceSpotter(face_model_dir).find,
    )


WORLDWIDE_ENV = "RELEASE_ME_GOOGLE_WORLDWIDE"  # "testing": Vision's global checks too, never for customers
NO_ONLINE_COPIES_NOTICE = ("Online copies of pictures and archive footage were NOT checked: Google offers that "
                           "search only outside Europe.")
NO_PICTURE_SERVICE_NOTICE = ("Logos, places and pictures on walls were NOT checked: no service that keeps them in "
                             "Europe is set up.")
OUTSIDE_EUROPE_NOTICE = ("Logos, places, published images and pictures are checked on Google's global service, which "
                         "may process those frames outside Europe. Speech and text are processed in Europe.")


def build_google_set(face_model_dir: Path | None, music_vendor: str = "mock") -> ProviderSet:
    """Real analysis: faces on our own servers; on-screen text, speech and, with Gemini set up, logos,
    places and pictures through Google Cloud in the EU. Nothing here is mocked: a stage with no service
    connected (music with vendor 'mock', fact checking) is absent, and the report says it was not checked.

    ``RELEASE_ME_GOOGLE_WORLDWIDE=testing`` uses Cloud Vision's global logo, landmark, picture and online-copy
    services instead. They are not offered in Europe, so this is refused on a live server."""
    import os

    from .gemini_sight import PICTURE_MODEL_ENV, EuropeanSight
    from .google_api import PROJECT_ENV, GoogleApiClient, GoogleApiError
    from .google_facts import GoogleFactCheckProvider
    from .google_pictures import GooglePictureProvider
    from .google_speech import DEFAULT_LANGUAGE, LANGUAGE_ENV, GoogleSpeechProvider
    from .google_vision import (GoogleLandmarkProvider, GoogleLogoProvider, GoogleTextProvider,
                                GoogleWebProvider, lettering_reader, page_reader, word_reader)
    from ..animals import AnimalCheck
    from ..photos import private_reader
    from ..badges import ClothingBadges, OwlBadgeBackend
    from ..logo_search import LogoSearch
    from ..age import OnnxAgeBackend
    from .local_faces import FaceSpotter, LocalFaceProvider, OpenCVFaceBackend
    from .vertex import DEFAULT_MODEL, TEST_KEY_NOTICE, connect_from_env, require_testing

    if face_model_dir is None:
        raise ValueError("Provider set 'google' requires RELEASE_ME_FACE_MODEL_DIR "
                         "(faces are matched on our own servers, never sent to Google)")
    client = GoogleApiClient.from_env()
    if not client.project:
        raise GoogleApiError(f"{PROJECT_ENV} is not set: it is part of Google's European addresses (docs/GOOGLE.md)")
    picture_model = OwlBadgeBackend(face_model_dir)
    worldwide = os.environ.get(WORLDWIDE_ENV, "").strip().lower()
    if worldwide not in ("", "testing"):
        raise GoogleApiError(f"{WORLDWIDE_ENV} must be 'testing' or left empty")
    if worldwide:
        require_testing(WORLDWIDE_ENV)
    gemini = connect_from_env()  # None until Gemini is configured: no fact checks, no AI picture check
    facts = GoogleFactCheckProvider.from_env(gemini) if gemini else None
    spotter = FaceSpotter(face_model_dir)
    sight = None
    visual: list[VisualItemProvider]
    if worldwide:
        visual = [GoogleLogoProvider(client), GoogleWebProvider(client), GooglePictureProvider(client, spotter),
                  GoogleLandmarkProvider(client), GoogleTextProvider(client)]
        notices = [OUTSIDE_EUROPE_NOTICE]
    elif gemini:
        model = os.environ.get(PICTURE_MODEL_ENV, DEFAULT_MODEL)
        sight = EuropeanSight(client, gemini.client, gemini.url(model))
        visual = [GoogleLogoProvider(sight), GooglePictureProvider(sight, spotter, search_online=False),
                  GoogleLandmarkProvider(sight), GoogleTextProvider(sight)]
        notices = [NO_ONLINE_COPIES_NOTICE]
    else:
        visual = [GoogleTextProvider(client)]
        notices = [NO_PICTURE_SERVICE_NOTICE, NO_ONLINE_COPIES_NOTICE]
    if gemini and not gemini.in_europe:
        notices.append(TEST_KEY_NOTICE)
    return ProviderSet(
        name="google",
        faces=LocalFaceProvider(OpenCVFaceBackend(face_model_dir), age=OnnxAgeBackend(face_model_dir)),
        visual=visual,
        audio=[] if music_vendor == "mock" else [build_music_provider(music_vendor)],
        speech=GoogleSpeechProvider(client, language=os.environ.get(LANGUAGE_ENV, DEFAULT_LANGUAGE)),
        facts=facts,
        notices=notices,
        sight=sight,
        badges=ClothingBadges(picture_model, lettering_reader(client)),
        logo_search=LogoSearch(),
        animals=AnimalCheck(picture_model),
        read_page=private_reader(page_reader(client), spotter.find),  # a form's faces never leave this server
        find_faces=spotter.find,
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
