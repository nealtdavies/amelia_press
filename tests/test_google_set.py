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
from release_me.providers import (AVAILABLE, OUTSIDE_EUROPE_NOTICE, ProviderSet, build_google_set,
                                  get_provider_set)
from release_me.providers.google_api import GoogleApiClient, GoogleApiError
from release_me.providers.google_facts import TEST_KEY_NOTICE
from release_me.providers.google_pictures import GooglePictureProvider
from release_me.providers.google_speech import GoogleSpeechProvider
from release_me.providers.google_vision import (GoogleLandmarkProvider, GoogleLogoProvider,
                                                GoogleTextProvider, GoogleWebProvider)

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


@pytest.mark.skipif(not (ROOT / "models" / "face_detection_yunet_2023mar.onnx").exists(),
                    reason="local face models not downloaded")
def test_the_set_is_real_end_to_end_with_nothing_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELEASE_ME_GOOGLE_API_KEY", "not-a-real-key")
    monkeypatch.setenv("RELEASE_ME_GOOGLE_PROJECT", "demo-project")
    monkeypatch.delenv("RELEASE_ME_VERTEX_API_KEY", raising=False)
    monkeypatch.delenv("RELEASE_ME_FACT_CHECK", raising=False)
    providers = build_google_set(ROOT / "models")
    assert providers.name == "google"
    assert [type(v) for v in providers.visual] == [GoogleLogoProvider, GoogleWebProvider, GooglePictureProvider,
                                                   GoogleLandmarkProvider, GoogleTextProvider]
    assert isinstance(providers.speech, GoogleSpeechProvider)
    assert providers.audio == [] and providers.facts is None  # no invented music or fact checks
    assert "not-a-real-key" not in repr(providers.speech) + repr(providers.visual)
    assert providers.notices == [OUTSIDE_EUROPE_NOTICE]


# ---- a whole run against a fake Google

class FakeFaces:
    """One person of unknown age, so the pipeline must black out their face before anything is sent."""

    name = "fake-faces"
    BOX = Box(t_s=0.0, x=0.1, y=0.1, w=0.3, h=0.4)  # position only; one box is made per frame below

    def analyse(self, frames: list[Frame], references) -> list[PersonCandidate]:
        boxes = [self.BOX.model_copy(update={"t_s": f.timestamp_s}) for f in frames]  # seen in every frame
        return [PersonCandidate(track_id="p1", appearances=[TimeRange(start_s=0, end_s=frames[-1].timestamp_s)],
                                age_band=AgeBand.UNKNOWN, boxes=boxes)]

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


def test_text_is_read_in_europe_and_only_what_europe_lacks_goes_elsewhere(sample_video: Path,
                                                                           tmp_path: Path) -> None:
    google = FakeGoogle()
    _run(sample_video, tmp_path, google)
    europe = "https://eu-vision.googleapis.com/v1/projects/demo-project/locations/eu/images:annotate"
    assert {feature for url, feature in google.sent if url == europe} == {"TEXT_DETECTION"}
    assert {feature for url, feature in google.sent if url != europe} == {
        "LOGO_DETECTION", "LANDMARK_DETECTION", "WEB_DETECTION"}
    assert {url for url, _ in google.sent if url != europe} == {
        "https://vision.googleapis.com/v1/images:annotate"}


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


@pytest.mark.skipif(not (ROOT / "models" / "face_detection_yunet_2023mar.onnx").exists(),
                    reason="local face models not downloaded")
def test_checking_facts_with_a_test_key_is_said_in_every_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELEASE_ME_GOOGLE_API_KEY", "not-a-real-key")
    monkeypatch.setenv("RELEASE_ME_GOOGLE_PROJECT", "demo-project")
    monkeypatch.setenv("RELEASE_ME_VERTEX_API_KEY", "not-a-real-key-either")
    monkeypatch.delenv("RELEASE_ME_FACT_CHECK", raising=False)
    monkeypatch.setenv("RELEASE_ME_BASE_URL", "http://localhost:8000")
    assert build_google_set(ROOT / "models").notices == [OUTSIDE_EUROPE_NOTICE, TEST_KEY_NOTICE]
