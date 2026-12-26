"""The 'google' provider set: its configuration rules, and a whole pipeline run against a fake Google."""

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from release_me.listing import ScanLevels, apply_levels
from release_me.models import AgeBand, Box, Frame, PersonCandidate, TimeRange
from release_me.pipeline import MOCK_NOTICE, WORDLESS_BRANDS_NOTICE, run_pipeline
from release_me.summary import split_notices
from release_me.logo_search import LogoSearch
from release_me.providers import (AVAILABLE, NO_ONLINE_COPIES_NOTICE, NO_PICTURE_SERVICE_NOTICE,
                                  OUTSIDE_EUROPE_NOTICE, WORLDWIDE_ENV, ProviderSet, build_google_set,
                                  get_provider_set, vertex)
from release_me.providers.gemini_sight import EuropeanSight
from release_me.providers.google_api import GoogleApiClient, GoogleApiError
from release_me.providers.google_pictures import GooglePictureProvider
from release_me.providers.google_speech import GoogleSpeechProvider
from release_me.providers.google_vision import (GoogleLandmarkProvider, GoogleLogoProvider,
                                                GoogleTextProvider, GoogleWebProvider)
from release_me.providers.vertex import GOOGLE_AI_ENV, TEST_KEY_NOTICE, VERTEX_KEY_ENV

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parent.parent


# ---- configuration

def test_google_is_a_selectable_provider_set() -> None:
    assert "google" in AVAILABLE


def test_the_set_needs_a_key_and_says_which_setting_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RELEASE_ME_GOOGLE_API_KEY", raising=False)
    with pytest.raises(GoogleApiError, match="RELEASE_ME_GOOGLE_API_KEY"):
        build_google_set(ROOT / "models")


def test_the_set_needs_the_project_for_the_european_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELEASE_ME_GOOGLE_API_KEY", "not-a-real-key")
    monkeypatch.delenv("RELEASE_ME_GOOGLE_PROJECT", raising=False)
    with pytest.raises(GoogleApiError, match="RELEASE_ME_GOOGLE_PROJECT"):
        build_google_set(ROOT / "models")


def test_the_set_needs_the_local_face_models(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELEASE_ME_GOOGLE_API_KEY", "not-a-real-key")
    with pytest.raises(ValueError, match="RELEASE_ME_FACE_MODEL_DIR"):
        get_provider_set("google", None)


needs_models = pytest.mark.skipif(not (ROOT / "models" / "face_detection_yunet_2023mar.onnx").exists(),
                                  reason="local face models not downloaded")


@pytest.fixture
def google_settings(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The Vision and Speech key and project, and nothing else set."""
    monkeypatch.setenv("RELEASE_ME_GOOGLE_API_KEY", "not-a-real-key")
    monkeypatch.setenv("RELEASE_ME_GOOGLE_PROJECT", "demo-project")
    for name in (GOOGLE_AI_ENV, VERTEX_KEY_ENV, WORLDWIDE_ENV, "RELEASE_ME_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(vertex, "server_account_token", lambda: lambda: "token")
    return monkeypatch


def _kinds(providers: ProviderSet) -> list[type]:
    return [type(v) for v in providers.visual]


@needs_models
def test_with_no_ai_model_only_text_is_read_and_nothing_can_leave_europe(google_settings) -> None:
    providers = build_google_set(ROOT / "models")
    assert providers.name == "google"
    assert _kinds(providers) == [GoogleTextProvider]
    assert isinstance(providers.speech, GoogleSpeechProvider)
    assert providers.audio == [] and providers.facts is None and providers.sight is None  # nothing invented
    assert providers.notices == [NO_PICTURE_SERVICE_NOTICE, NO_ONLINE_COPIES_NOTICE]
    assert "not-a-real-key" not in repr(providers.speech) + repr(providers.visual)


@needs_models
def test_the_ai_model_in_europe_does_logos_places_and_pictures(google_settings) -> None:
    google_settings.setenv(GOOGLE_AI_ENV, "eu")
    providers = build_google_set(ROOT / "models")
    assert _kinds(providers) == [GoogleLogoProvider, GooglePictureProvider, GoogleLandmarkProvider,
                                 GoogleTextProvider]  # no search for online copies
    assert isinstance(providers.sight, EuropeanSight)
    assert providers.visual[1].search_online is False
    assert isinstance(providers.logo_search, LogoSearch)  # missed logos are looked for on our own server
    assert providers.facts is not None and providers.facts.in_europe
    assert providers.notices == [NO_ONLINE_COPIES_NOTICE]


@needs_models
def test_using_a_test_key_is_said_in_every_report(google_settings) -> None:
    google_settings.setenv(VERTEX_KEY_ENV, "not-a-real-key-either")
    google_settings.setenv("RELEASE_ME_BASE_URL", "http://localhost:8000")
    assert build_google_set(ROOT / "models").notices == [NO_ONLINE_COPIES_NOTICE, TEST_KEY_NOTICE]


@needs_models
def test_the_worldwide_checks_are_asked_for_by_name_and_said_in_the_report(google_settings) -> None:
    google_settings.setenv(WORLDWIDE_ENV, "on")
    providers = build_google_set(ROOT / "models")
    assert _kinds(providers) == [GoogleLogoProvider, GoogleWebProvider, GooglePictureProvider,
                                 GoogleLandmarkProvider, GoogleTextProvider]
    assert providers.notices == [OUTSIDE_EUROPE_NOTICE]


@needs_models
def test_the_worldwide_checks_run_on_a_live_server_and_the_switch_takes_one_word(google_settings) -> None:
    google_settings.setenv(WORLDWIDE_ENV, "on")
    google_settings.setenv("RELEASE_ME_BASE_URL", "https://releaseme.example")
    assert build_google_set(ROOT / "models").notices == [OUTSIDE_EUROPE_NOTICE]
    google_settings.setenv(WORLDWIDE_ENV, "yes")
    with pytest.raises(GoogleApiError, match=WORLDWIDE_ENV):
        build_google_set(ROOT / "models")


# ---- a whole run against a fake Google

class FakeFaces:
    """One person of unknown age, so the pipeline must black out their face before anything is sent."""

    name = "fake-faces"
    BOX = Box(t_s=0.0, x=0.1, y=0.1, w=0.3, h=0.4)  # position only; one box is made per frame below

    def __init__(self, age_band: AgeBand = AgeBand.UNKNOWN) -> None:
        self.age_band = age_band

    def analyse(self, frames: list[Frame], references) -> list[PersonCandidate]:
        boxes = [self.BOX.model_copy(update={"t_s": f.timestamp_s}) for f in frames]  # seen in every frame
        return [PersonCandidate(track_id="p1", appearances=[TimeRange(start_s=0, end_s=frames[-1].timestamp_s)],
                                age_band=self.age_band, boxes=boxes)]

    def lookup_public_figures(self, people, limit: int) -> int:
        return 0


class FakeGoogle:
    """Answers each Google call from recorded replies, and keeps what was sent for inspection."""

    def __init__(self) -> None:
        self.vision_images: list[bytes] = []
        self.hosts: set[str] = set()
        self.sent: list[tuple[str, str]] = []  # (address, what was asked of it)

    def __call__(self, url: str, headers: dict, body: bytes, timeout: float):
        self.hosts.add(url.split("/")[2])
        assert headers["X-Goog-Api-Key"] == "fake-key" and b"fake-key" not in body
        payload = json.loads(body)
        if "speech" in url:
            return 200, (FIXTURES / "speech_brooklyn.json").read_bytes()
        replies = []
        self.sent += [(url, request["features"][0]["type"]) for request in payload["requests"]]
        for request in payload["requests"]:
            self.vision_images.append(base64.b64decode(request["image"]["content"]))
            replies.append({})  # nothing found: the point here is what was sent, not what came back
        return 200, json.dumps({"responses": replies}).encode()


def _providers(google: FakeGoogle) -> ProviderSet:
    client = GoogleApiClient("fake-key", project="demo-project", transport=google, sleep=lambda s: None)
    return ProviderSet(name="google", faces=FakeFaces(),
                       visual=[GoogleLogoProvider(client), GoogleWebProvider(client),
                               GoogleLandmarkProvider(client), GoogleTextProvider(client)],
                       audio=[], speech=GoogleSpeechProvider(client), facts=None)


def _run(sample_video: Path, tmp_path: Path, google: FakeGoogle):
    return run_pipeline(job_id="g", title="Google test", video=sample_video, work_dir=tmp_path, releases=[],
                        providers=_providers(google), scene_threshold=0.4, allow_public_figures=False,
                        budget_usd=6.0)


def test_nothing_unmasked_leaves_the_server_and_masked_copies_are_deleted(sample_video: Path,
                                                                           tmp_path: Path) -> None:
    google = FakeGoogle()
    report = _run(sample_video, tmp_path, google)
    assert google.vision_images, "no frames were sent to Vision at all"
    for data in google.vision_images:
        with Image.open(io.BytesIO(data)) as img:
            x = round((FakeFaces.BOX.x + FakeFaces.BOX.w / 2) * img.width)
            y = round((FakeFaces.BOX.y + FakeFaces.BOX.h / 2) * img.height)
            assert max(img.convert("RGB").getpixel((x, y))) < 25, "a face region was sent uncovered"
    assert not (tmp_path / "masked").exists()
    assert any("blacked out" in n and "CHD-08" in n for n in report.notices)


def test_only_google_vision_and_speech_are_contacted(sample_video: Path, tmp_path: Path) -> None:
    google = FakeGoogle()
    _run(sample_video, tmp_path, google)
    assert google.hosts == {"vision.googleapis.com", "eu-vision.googleapis.com", "eu-speech.googleapis.com"}


def test_with_the_worldwide_checks_text_is_still_read_in_europe(sample_video: Path, tmp_path: Path) -> None:
    google = FakeGoogle()
    _run(sample_video, tmp_path, google)
    europe = "https://eu-vision.googleapis.com/v1/projects/demo-project/locations/eu/images:annotate"
    assert {feature for url, feature in google.sent if url == europe} == {"TEXT_DETECTION"}
    assert {feature for url, feature in google.sent if url != europe} == {
        "LOGO_DETECTION", "LANDMARK_DETECTION", "WEB_DETECTION"}
    assert {url for url, _ in google.sent if url != europe} == {
        "https://vision.googleapis.com/v1/images:annotate"}


def test_an_adult_face_is_never_part_of_the_search_for_online_copies(sample_video: Path, tmp_path: Path) -> None:
    google = FakeGoogle()
    providers = _providers(google)
    providers.faces = FakeFaces(AgeBand.ADULT)
    report = run_pipeline(job_id="g", title="Google test", video=sample_video, work_dir=tmp_path, releases=[],
                          providers=providers, scene_threshold=0.4, allow_public_figures=False, budget_usd=6.0)
    covered: dict[str, set[bool]] = {}
    for (_, feature), data in zip(google.sent, google.vision_images, strict=True):
        with Image.open(io.BytesIO(data)) as img:
            x = round((FakeFaces.BOX.x + FakeFaces.BOX.w / 2) * img.width)
            y = round((FakeFaces.BOX.y + FakeFaces.BOX.h / 2) * img.height)
            covered.setdefault(feature, set()).add(max(img.convert("RGB").getpixel((x, y))) < 25)
    assert covered["WEB_DETECTION"] == {True}
    assert covered["LOGO_DETECTION"] == {False} and covered["LANDMARK_DETECTION"] == {False}
    assert any(n.startswith("Every face found was blacked out in") for n in report.notices)
    assert not any("CHD-08" in n for n in report.notices)  # nothing was covered on account of age
    assert not (tmp_path / "masked").exists()


def test_the_report_is_honest_about_what_was_not_checked(sample_video: Path, tmp_path: Path) -> None:
    report = _run(sample_video, tmp_path, FakeGoogle())
    assert MOCK_NOTICE not in report.notices  # real services, so no "demo data" banner
    assert "Music was NOT identified: no music recognition service is connected." in report.notices
    assert WORDLESS_BRANDS_NOTICE in split_notices(report.notices)[0]  # shown as a gap, never folded away
    assert any(n.startswith("Facts stated in the programme were NOT checked") for n in report.notices)


class SceneGoogle(FakeGoogle):
    """A programme whose title card matches online, with a wrong landmark, a right one and a flag."""

    def __call__(self, url: str, headers: dict, body: bytes, timeout: float):
        if "speech" in url:
            return super().__call__(url, headers, body, timeout)
        payload = json.loads(body)
        feature = payload["requests"][0]["features"][0]["type"]
        self.hosts.add(url.split("/")[2])
        self.vision_images += [base64.b64decode(r["image"]["content"]) for r in payload["requests"]]
        poly = {"vertices": [{"x": 1, "y": 1}, {"x": 20, "y": 1}, {"x": 20, "y": 20}, {"x": 1, "y": 20}]}
        reply: dict
        if feature == "TEXT_DETECTION":
            reply = json.loads((FIXTURES / "vision_text_batch.json").read_text())["responses"][0]  # the title
        elif feature == "WEB_DETECTION":
            reply = {"webDetection": {"fullMatchingImages": [{"url": "https://example.com/promo.jpg"}],
                                      "bestGuessLabels": [{"label": "sunflower"}],
                                      "webEntities": [{"description": "sunflower", "score": 0.9}]}}
        elif feature == "LANDMARK_DETECTION":
            reply = {"landmarkAnnotations": [
                {"description": "Plaza De Mayo", "score": 0.19, "boundingPoly": poly},
                {"description": "Brooklyn Bridge", "score": 0.2, "boundingPoly": poly}]}
        else:
            reply = {"logoAnnotations": [{"description": "Union Jack", "score": 0.7, "boundingPoly": poly},
                                         {"description": "Samsung", "score": 0.9, "boundingPoly": poly}]}
        return 200, json.dumps({"responses": [reply for _ in payload["requests"]]}).encode()


def test_title_graphics_and_flags_are_set_aside_and_a_weak_place_is_only_for_those_who_want_everything(
        sample_video: Path, tmp_path: Path) -> None:
    google = SceneGoogle()
    # The title is the word in the text fixture, which stands in for the title card.
    report = run_pipeline(job_id="g", title="Google", video=sample_video, work_dir=tmp_path, releases=[],
                          providers=_providers(google), scene_threshold=0.4, allow_public_figures=False,
                          budget_usd=6.0)
    labels = {f.label for f in report.findings}
    assert "sunflower" not in labels  # the title card's online match
    assert "Union Jack" not in labels
    standard = {f.label for f in apply_levels(report, ScanLevels()).findings}
    assert "Possibly Plaza De Mayo (19%)" in labels - standard and "Possibly Brooklyn Bridge (20%)" in standard
    assert "Possibly Brooklyn Bridge (20%)" in labels  # "how old is the Brooklyn Bridge" is spoken
    notices = " | ".join(report.notices)
    assert "inside the programme's own title graphics" in notices and "sunflower" in notices
    assert "not treated as branding: Union Jack" in notices
    bridge = next(f for f in report.findings if "Brooklyn Bridge" in f.label)
    assert bridge.attributes["corroboration"].startswith("speech at 0:00")


def test_a_scan_with_the_ai_model_costs_what_the_model_used(sample_video: Path, tmp_path: Path) -> None:
    sent: list[str] = []

    def google(url, headers, body, timeout):
        sent.append(url.split("/")[2])
        if "aiplatform" in url:
            found = json.dumps({"logos": [], "characters": [], "places": [], "pictures": []})
            return 200, json.dumps({"candidates": [{"content": {"parts": [{"text": found}]}}],
                                    "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}}).encode()
        if "speech" in url:
            return 200, (FIXTURES / "speech_brooklyn.json").read_bytes()
        return 200, json.dumps({"responses": [{} for _ in json.loads(body)["requests"]]}).encode()

    client = GoogleApiClient("fake-key", project="demo-project", transport=google, sleep=lambda s: None)
    sight = EuropeanSight(client, client, vertex.model_url("gemini-4-hydrogen", "demo-project", True))
    providers = ProviderSet(name="google", faces=FakeFaces(), audio=[], facts=None, sight=sight,
                            visual=[GoogleLogoProvider(sight), GoogleLandmarkProvider(sight),
                                    GoogleTextProvider(sight)],
                            speech=GoogleSpeechProvider(client), notices=[NO_ONLINE_COPIES_NOTICE])
    report = run_pipeline(job_id="g", title="Google test", video=sample_video, work_dir=tmp_path, releases=[],
                          providers=providers, scene_threshold=0.4, allow_public_figures=False, budget_usd=6.0)
    assert set(sent) == {"aiplatform.eu.rep.googleapis.com", "eu-vision.googleapis.com", "eu-speech.googleapis.com"}
    frames = sent.count("aiplatform.eu.rep.googleapis.com")
    lines = {line.key: line for line in report.cost.lines}
    assert lines["gemini_input"].quantity == 1000 * frames and lines["gemini_output"].quantity == 100 * frames
    assert lines["vision_logo"].usd == lines["vision_landmark"].usd == lines["vision_object"].usd == 0
    assert NO_ONLINE_COPIES_NOTICE in split_notices(report.notices)[0]  # shown as a gap, never folded away
    assert lines["vision_web"].quantity == 0  # no online search is connected, so none is costed or claimed
    assert not any("published images" in n for n in report.notices)
