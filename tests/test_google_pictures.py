"""Pictures seen inside a shot (providers/google_pictures.py). Drawn pictures stand in for real footage."""

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from release_me.models import FindingType, Frame
from release_me.providers.google_api import GoogleApiClient
from release_me.providers.google_pictures import GooglePictureProvider
from release_me.providers.google_vision import Hit

pytest.importorskip("cv2")
SIZE = (640, 360)


def _art(seed: int) -> Image.Image:
    """A picture with plenty of detail, different for each seed."""
    blocks = np.random.default_rng(seed).integers(0, 255, (24, 32, 3), dtype=np.uint8)
    return Image.fromarray(blocks).resize((320, 240), Image.Resampling.NEAREST)


def _shot(directory: Path, index: int, *pictures: tuple[int, tuple[int, int], tuple[int, int]]) -> tuple[Frame, dict]:
    """A room with pictures (seed, position, size) on the wall, and Google's answer for it."""
    room = Image.new("RGB", SIZE, (120, 110, 100))
    found = []
    for seed, (x, y), (w, h) in pictures:
        room.paste(_art(seed).resize((w, h), Image.Resampling.LANCZOS), (x, y))
        corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
        found.append({"name": "Picture frame", "score": 0.8, "boundingPoly": {
            "normalizedVertices": [{"x": a / SIZE[0], "y": b / SIZE[1]} for a, b in corners]}})
    path = directory / f"{index}.png"
    room.save(path)
    return Frame(index=index, timestamp_s=index * 10.0, path=str(path)), {"localizedObjectAnnotations": found}


class FakeWeb:
    def __init__(self, reply: dict | None = None, status: int = 200) -> None:
        self.reply, self.status, self.sent = reply or {"webDetection": {}}, status, 0

    def __call__(self, url, headers, body, timeout):
        requests = json.loads(body)["requests"]
        assert all(r["features"] == [{"type": "WEB_DETECTION"}] for r in requests)
        self.sent += len(requests)
        return self.status, json.dumps({"responses": [self.reply for _ in requests]}).encode()


def _run(shots: list[tuple[Frame, dict]], web: FakeWeb, face=lambda image: False, **kwargs):
    provider = GooglePictureProvider(GoogleApiClient("k", transport=web, sleep=lambda s: None), face, **kwargs)
    frames = [f for f, _ in shots]
    return provider, provider.parse([Hit(i, f, SIZE, reply) for i, (f, reply) in enumerate(shots)], frames)


def test_the_same_picture_in_two_shots_is_one_finding_and_one_lookup(tmp_path: Path) -> None:
    web = FakeWeb()
    provider, [item] = _run([_shot(tmp_path, 0, (1, (50, 40), (240, 180))),
                             _shot(tmp_path, 1, (1, (300, 60), (220, 165)))], web)
    assert item.finding_type is FindingType.ARTWORK and item.label == "Picture or poster"
    assert item.attributes["seen_in_frames"] == "2" and web.sent == 1
    assert provider.extra_units == {"vision_web": 1}


def test_small_background_pictures_are_gathered_into_one_finding(tmp_path: Path) -> None:
    shot = _shot(tmp_path, 0, (1, (20, 20), (100, 75)), (2, (200, 20), (100, 75)), (3, (400, 20), (100, 75)))
    _, [item] = _run([shot], FakeWeb())
    assert item.label == "Background pictures (3)" and item.attributes["grouped"] == "3" and len(item.boxes) == 3


def test_a_small_picture_with_a_copy_online_gets_its_own_finding(tmp_path: Path) -> None:
    image = {"url": "https://www.gettyimages.co.uk/1.jpg"}
    web = FakeWeb({"webDetection": {"bestGuessLabels": [{"label": "sunflowers"}], "pagesWithMatchingImages": [
        {"url": "https://www.gettyimages.co.uk/detail/1", "partialMatchingImages": [image]}]}})
    _, [item] = _run([_shot(tmp_path, 0, (1, (20, 20), (100, 75)))], web)
    assert item.label == "Picture found online: sunflowers"
    assert item.attributes["likely_origin"] == "stock library"
    assert [e.source_url for e in item.evidence if e.source_url] == ["https://www.gettyimages.co.uk/detail/1"]


def test_a_picture_with_a_face_is_never_sent_out(tmp_path: Path) -> None:
    web = FakeWeb()
    _, [item] = _run([_shot(tmp_path, 0, (1, (50, 40), (240, 180)))], web, face=lambda image: True)
    assert web.sent == 0 and item.label == "Picture with a face visible"
    _, [item] = _run([_shot(tmp_path, 0, (1, (50, 40), (240, 180)))], web, face=None)  # cannot tell: not sent
    assert web.sent == 0 and "not searched for online" in item.evidence[0].detail


def test_pictures_that_could_not_be_looked_up_are_not_called_clean(tmp_path: Path) -> None:
    shot = _shot(tmp_path, 0, (1, (50, 40), (240, 180)))
    provider, [item] = _run([shot], FakeWeb(status=400))
    assert "It was not searched for online" in item.evidence[0].detail
    assert any("not checked for a copy online" in n for n in provider.notices)
    provider, [item] = _run([shot], FakeWeb(), max_lookups=0)
    assert any("1 picture(s) were not checked" in n for n in provider.notices)
