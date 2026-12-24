"""The AI picture check (providers/gemini_sight.py), against a stand-in for Google.

Its replies are built from Google's published request and reply shapes; no reply here was recorded from the live
model.
"""

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from release_me.models import FindingType, Frame
from release_me.providers.gemini_sight import SCHEMA, EuropeanSight, as_vision
from release_me.providers.google_api import GoogleApiClient, GoogleApiError
from release_me.providers.google_pictures import GooglePictureProvider
from release_me.providers.google_vision import GoogleLandmarkProvider, GoogleLogoProvider
from release_me.trademarks import TRADEMARK_LABEL

GEMINI_URL = ("https://aiplatform.eu.rep.googleapis.com/v1/projects/demo/locations/eu/publishers/google/models/"
              "gemini-4-hydrogen:generateContent")
EU_VISION = "https://eu-vision.googleapis.com/v1/projects/demo/locations/eu/images:annotate"

FOUND = {
    "logos": [{"name": "Acme", "confidence": 0.95, "box_2d": [100, 200, 300, 600]}],
    "characters": [{"name": "mickey mouse", "confidence": 0.9, "box_2d": [500, 100, 700, 300]}],
    "places": [{"name": "Tower Bridge", "confidence": 0.6}],
    "pictures": [{"confidence": 0.8, "box_2d": [100, 100, 600, 500]}],
}


class Google:
    """Gemini and Vision's EU text reader. Keeps every request."""

    def __init__(self, found: dict | str = FOUND) -> None:
        self.found, self.sent = found, []

    def __call__(self, url, headers, body, timeout):
        payload = json.loads(body)
        self.sent.append((url, headers, payload))
        if url == GEMINI_URL:
            text = self.found if isinstance(self.found, str) else json.dumps(self.found)
            return 200, json.dumps({
                "candidates": [{"content": {"parts": [{"text": "thinking", "thought": True}, {"text": text}]}}],
                "usageMetadata": {"promptTokenCount": 1400, "candidatesTokenCount": 80,
                                  "thoughtsTokenCount": 20}}).encode()
        assert url == EU_VISION, f"something was sent to {url}"
        return 200, json.dumps({"responses": [{"fullTextAnnotation": {"text": "ACME"}}
                                              for _ in payload["requests"]]}).encode()

    def to_gemini(self) -> list[dict]:
        return [payload for url, _, payload in self.sent if url == GEMINI_URL]


def _sight(google: Google) -> EuropeanSight:
    vision = GoogleApiClient("vision-key", project="demo", transport=google, sleep=lambda s: None)
    gemini = GoogleApiClient(token=lambda: "server-token", project="demo", transport=google, sleep=lambda s: None)
    return EuropeanSight(vision, gemini, GEMINI_URL)


def _frames(tmp_path: Path, count: int = 1) -> list[Frame]:
    frames = []
    for i in range(count):
        path = tmp_path / f"{i}.jpg"
        Image.new("RGB", (1000, 500), (10 * i, 120, 200)).save(path, "JPEG")
        frames.append(Frame(index=i, timestamp_s=float(i * 5), path=str(path)))
    return frames


def test_boxes_are_turned_round_and_scaled_to_the_picture() -> None:
    [logo] = as_vision(FOUND, "LOGO_DETECTION", 1000, 500)["logoAnnotations"]
    assert logo["description"] == "Acme" and logo["score"] == 0.95
    assert logo["boundingPoly"]["vertices"][0] == {"x": 200.0, "y": 50.0}  # [ymin, xmin, ...] -> x, y
    assert logo["boundingPoly"]["vertices"][2] == {"x": 600.0, "y": 150.0}
    [picture] = as_vision(FOUND, "OBJECT_LOCALIZATION", 1000, 500)["localizedObjectAnnotations"]
    assert picture["boundingPoly"]["normalizedVertices"][2] == {"x": 0.5, "y": 0.6}


@pytest.mark.parametrize("box", [None, [1, 2, 3], ["a", 1, 2, 3], [500, 500, 400, 600]])
def test_a_box_that_makes_no_sense_is_dropped_but_the_name_is_kept(box) -> None:
    seen = {"logos": [{"name": "Acme", "confidence": "high", "box_2d": box}, {"name": "  "}, "junk"],
            "pictures": [{"confidence": 1, "box_2d": box}]}
    [logo] = as_vision(seen, "LOGO_DETECTION", 100, 100)["logoAnnotations"]
    assert logo == {"description": "Acme", "score": 0.0}
    assert as_vision(seen, "OBJECT_LOCALIZATION", 100, 100) == {"localizedObjectAnnotations": []}
    assert as_vision({"places": "none"}, "LANDMARK_DETECTION", 100, 100) == {"landmarkAnnotations": []}


def test_each_picture_is_asked_about_once_for_logos_places_and_pictures(tmp_path: Path) -> None:
    google = Google()
    sight = _sight(google)
    frames = _frames(tmp_path, 2)
    logos = GoogleLogoProvider(sight).analyse(frames)
    places = GoogleLandmarkProvider(sight).analyse(frames)
    pictures = GooglePictureProvider(sight, lambda image: False, search_online=False).analyse(frames)
    assert len(google.to_gemini()) == 2  # two frames, three analysers
    assert (sight.usage.input_tokens, sight.usage.output_tokens) == (2800, 200)

    request = google.to_gemini()[0]
    image, prompt = request["contents"][0]["parts"]
    assert image["inlineData"]["mimeType"] == "image/jpeg"
    assert Image.open(io.BytesIO(base64.b64decode(image["inlineData"]["data"]))).size == (1000, 500)
    assert "Do not identify, name or describe any person" in prompt["text"]
    assert request["generationConfig"] == {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                                           "thinkingConfig": {"thinkingLevel": "LOW"}}

    by_label = {item.label: item for item in logos}
    assert by_label["Acme"].evidence[0].detail.startswith("Gemini logo detection: the model's own confidence 0.95")
    mickey = by_label[f"{TRADEMARK_LABEL}Mickey Mouse (Disney)"]
    assert mickey.finding_type is FindingType.LOGO and mickey.attributes["brand_kind"] == "trademark"
    assert mickey.evidence[0].detail.startswith("Gemini recognised Mickey Mouse (Disney)")
    [bridge] = places
    assert bridge.label == "Tower Bridge" and "Gemini landmark detection" in bridge.evidence[0].detail
    assert [p.label for p in pictures] == ["Picture or poster"] * 2  # plain frames: nothing matches them up
    assert all("not searched for online" in p.evidence[0].detail for p in pictures)


def test_text_is_read_by_vision_in_europe_and_nothing_else_can_leave(tmp_path: Path) -> None:
    google = Google()
    sight = _sight(google)
    GoogleLogoProvider(sight).analyse(_frames(tmp_path))  # reads the lettering on the logo
    assert {url for url, _, _ in google.sent} == {GEMINI_URL, EU_VISION}
    by_url = {url: headers for url, headers, _ in google.sent}
    assert by_url[GEMINI_URL]["Authorization"] == "Bearer server-token"
    assert by_url[EU_VISION]["X-Goog-Api-Key"] == "vision-key"
    sent = len(google.sent)
    with pytest.raises(GoogleApiError, match="only outside Europe"):
        sight.vision_url("WEB_DETECTION")
    with pytest.raises(GoogleApiError, match="only outside Europe"):
        sight.post_json("anything", {"requests": [{"features": [{"type": "WEB_DETECTION"}]}]})
    assert len(google.sent) == sent


def test_an_answer_that_cannot_be_read_is_reported_as_not_checked(tmp_path: Path) -> None:
    provider = GoogleLogoProvider(_sight(Google(found="not json")))
    assert provider.analyse(_frames(tmp_path)) == []
    assert "Gemini's answer could not be read" in provider.notices[0] and "NOT checked" in provider.notices[0]


def test_a_new_scan_forgets_the_last_one(tmp_path: Path) -> None:
    google = Google()
    sight = _sight(google)
    frames = _frames(tmp_path)
    GoogleLandmarkProvider(sight).analyse(frames)
    sight.begin_scan()
    assert sight.usage.input_tokens == 0
    GoogleLandmarkProvider(sight).analyse(frames)
    assert len(google.to_gemini()) == 2
