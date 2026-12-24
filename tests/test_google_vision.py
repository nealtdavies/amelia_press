"""Google Vision adapters, tested on replies recorded from the live service (tests/fixtures)."""

import base64
import json
from pathlib import Path

import pytest
from PIL import Image

from release_me.keyframes import appearance_ranges
from release_me.models import FindingType, Frame
from release_me.providers import google_vision
from release_me.providers.google_api import GoogleApiClient
from release_me.providers.google_vision import (MAX_IMAGES_PER_REQUEST, GoogleLandmarkProvider,
                                                GoogleLogoProvider, GoogleTextProvider, GoogleWebProvider,
                                                Hit, box_from_poly, classify_text)

FIXTURES = Path(__file__).parent / "fixtures"
SIZE = (640, 427)  # the sample picture the fixtures were recorded on (page size in the text reply)


def _reply(name: str, index: int = 0) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())["responses"][index]


def _frames(count: int, step: float = 2.0, directory: Path | None = None) -> list[Frame]:
    out = []
    for i in range(count):
        path = ""
        if directory is not None:
            path = str(directory / f"f{i}.jpg")
            Image.new("RGB", (64, 48), (i * 10 % 255, 0, 0)).save(path, "JPEG")
        out.append(Frame(index=i, timestamp_s=i * step, path=path))
    return out


def _hit(position: int, frames: list[Frame], reply: dict, size=SIZE) -> Hit:
    return Hit(position, frames[position], size, reply)


# ---- geometry and appearances

def test_vertices_that_leave_out_zero_coordinates_still_give_a_full_frame_box() -> None:
    poly = _reply("vision_landmark")["landmarkAnnotations"][0]["boundingPoly"]
    assert poly["vertices"][0] == {} and poly["vertices"][1] == {"x": 640}  # as Google sent them
    box = box_from_poly(poly, (640, 426), 1.5)
    assert (box.x, box.y, box.w, box.h, box.t_s) == (0.0, 0.0, 1.0, 1.0, 1.5)


def test_a_logo_polygon_becomes_fractions_of_the_picture() -> None:
    poly = _reply("vision_logo")["logoAnnotations"][0]["boundingPoly"]
    box = box_from_poly(poly, SIZE, 0.0)
    assert (box.x, box.y, box.w, box.h) == (round(41 / 640, 4), round(50 / 427, 4),
                                            round(407 / 640, 4), round(243 / 427, 4))


def test_degenerate_or_missing_polygons_give_no_box() -> None:
    assert box_from_poly({}, SIZE, 0) is None
    assert box_from_poly({"vertices": [{"x": 5, "y": 5}] * 4}, SIZE, 0) is None


def test_consecutive_detections_merge_and_each_run_lasts_until_the_next_analysed_frame() -> None:
    frames = _frames(8, step=2.0)
    ranges = appearance_ranges([1, 2, 3, 6], frames)
    assert [(r.start_s, r.end_s) for r in ranges] == [(2.0, 8.0), (12.0, 14.0)]  # 3 ends at frame 4 (8 s)


def test_a_run_never_extends_more_than_the_coverage_interval() -> None:
    frames = [Frame(index=i, timestamp_s=t, path="") for i, t in enumerate([0.0, 60.0])]
    assert [(r.start_s, r.end_s) for r in appearance_ranges([0], frames)] == [(0.0, 10.0)]


def test_the_last_frame_is_a_single_moment() -> None:
    frames = _frames(3)
    assert [(r.start_s, r.end_s) for r in appearance_ranges([2], frames)] == [(4.0, 4.0)]


# ---- parsing real replies

def _reader(text: str = "Google", calls: list | None = None) -> GoogleApiClient:
    """A Google that reads ``text`` on any logo it is asked about."""
    def transport(url, headers, body, timeout):
        requests = json.loads(body)["requests"]
        assert all(r["features"] == [{"type": "TEXT_DETECTION"}] for r in requests)
        if calls is not None:
            calls.append(len(requests))
        reply = {"fullTextAnnotation": {"text": text}} if text else {}
        return 200, json.dumps({"responses": [reply for _ in requests]}).encode()
    return GoogleApiClient("k", project="demo", transport=transport, sleep=lambda s: None)


def _logo(name: str, score: float, x: int = 10) -> dict:
    return {"description": name, "score": score, "boundingPoly": {"vertices": [
        {"x": x, "y": 10}, {"x": x + 100, "y": 10}, {"x": x + 100, "y": 60}, {"x": x, "y": 60}]}}


def test_logo_reply(tmp_path: Path) -> None:
    frames = _frames(2, directory=tmp_path)
    provider = GoogleLogoProvider(_reader())  # scored 0.76, so its lettering is read to confirm it
    [item] = provider.parse([_hit(0, frames, _reply("vision_logo"))], frames)
    assert provider.extra_units == {"vision_text": 1}
    assert (item.label, item.finding_type) == ("Google", FindingType.LOGO)
    assert item.confidence == pytest.approx(0.7605, abs=1e-3)
    assert item.attributes == {"mid": "/m/045c7b", "lettering": "Google"}
    assert item.max_frame_share == round((407 / 640) * (243 / 427), 4)
    assert len(item.boxes) == 1 and "best score 0.76" in item.evidence[0].detail


def test_the_same_logo_in_two_frames_is_one_item_with_two_boxes(tmp_path: Path) -> None:
    frames = _frames(3, directory=tmp_path)
    reply = _reply("vision_logo")
    [item] = GoogleLogoProvider(_reader()).parse([_hit(0, frames, reply), _hit(1, frames, reply)], frames)
    assert len(item.boxes) == 2 and [(a.start_s, a.end_s) for a in item.appearances] == [(0.0, 4.0)]


def test_logos_that_cannot_be_confirmed_become_one_finding_that_says_what_is_written(tmp_path: Path) -> None:
    frames, calls = _frames(3, directory=tmp_path), []
    provider = GoogleLogoProvider(_reader("OHA", calls))  # too little to confirm or rule out a name
    items = provider.parse([_hit(0, frames, {"logoAnnotations": [_logo("Marmite", 0.73)]}),
                            _hit(1, frames, {"logoAnnotations": [_logo("Acme", 0.93), _logo("Haro", 0.6, 300)]})],
                           frames)
    assert [i.label for i in items] == ["Acme", "Unclear logos to identify (2)"]
    assert calls == [3]
    assert items[1].attributes["grouped"] == "2" and len(items[1].boxes) == 2
    assert items[1].evidence[0].detail == '0:00: the lettering reads "OHA"'  # the unreliable name is not repeated


def test_a_high_score_does_not_keep_a_name_the_lettering_contradicts(tmp_path: Path) -> None:
    frames = _frames(1, directory=tmp_path)
    reply = {"logoAnnotations": [_logo("Marmite", 0.84)]}
    [item] = GoogleLogoProvider(_reader("GEMITE")).parse([_hit(0, frames, reply)], frames)
    assert item.label == "Unclear logo to identify (1)"
    [item] = GoogleLogoProvider(_reader("")).parse([_hit(0, frames, reply)], frames)
    assert item.label == "Marmite"  # nothing written on it to say otherwise


@pytest.mark.parametrize(("name", "lettering", "expected"), [
    ("Marmite", "GEMITE", True), ("Marmite", "", False), ("Nissan", "YHG 247", False), ("Boston Bruins", "B", False),
    ("TCL Technology", "TCL inverter", False), ("Harley-Davidson", "BARLEY SUNT CON THE", False),
    ("BBC Radio 1", "RADIO 18", False), ("Lanvin", "PARIS", True),
    ("Citibank", "citi", False), ("LOS40", "B", True), ("Helly Hansen", "HH", False), ("Brooklyn Nets", "NEW", False)])
def test_lettering_disagrees_only_when_it_plainly_says_something_else(name, lettering, expected) -> None:
    assert google_vision.lettering_disagrees(name, lettering) is expected


@pytest.mark.parametrize(("name", "lettering", "score", "expected"), [
    ("Boss Audio", "BOSS", 0.55, "Boss (possibly Boss Audio)"),
    ("Irwin Industrial Tools", "IRWIN QUICL", 0.72, "Irwin (possibly Irwin Industrial Tools)"),
    ("Sharp Corporation", "SHARP", 0.60, "Sharp Corporation"),  # "Corporation" is never on the product
    ("Columbia Sportswear", "Columbia", 0.91, "Columbia Sportswear"), ("Nike", "", 0.60, "Nike")])
def test_a_weak_match_leads_with_the_part_that_was_read(name, lettering, score, expected) -> None:
    assert google_vision.shown_name(name, lettering, score) == expected


def test_an_unclear_logo_with_a_known_brands_name_on_it_joins_that_brand() -> None:
    def logo(label: str, lettering: str, position: int) -> google_vision._Logo:
        return google_vision._Logo(label, "", positions=[position], score=0.7, lettering=lettering)

    brand = logo("Hotel Chocolat", "HOTEL Chocolat", 0)
    code, hotel = logo("Barcode Scanner", "Scan for more Hotel Chocolat", 4), logo("X", "Hotel Ibis", 5)
    blank = logo("Y", "", 6)
    assert google_vision.join_known([code, hotel, blank], [brand]) == [hotel, blank]  # "hotel" alone proves nothing
    assert brand.positions == [0, 4]


def test_two_names_for_the_same_sign_are_one_logo(tmp_path: Path) -> None:
    frames = _frames(3, directory=tmp_path)
    hits = [_hit(i, frames, {"logoAnnotations": [_logo("BBC Radio 1", 0.97)]
                             + ([_logo("BBC", 0.9)] if i == 0 else [])}) for i in range(2)]
    [item] = GoogleLogoProvider(_reader("BBC RADIO 1")).parse(hits, frames)
    assert item.label == "BBC Radio 1" and item.attributes["also_matched_as"] == "BBC" and len(item.boxes) == 2


@pytest.mark.parametrize(("name", "lettering", "expected"), [
    ("Metal Mulisha", "METAL", True), ("Marmite", "GEMITE", False), ("BBC Radio 2", "C ADIO", False),
    ("BBC Radio 2", "BBC RADIO 1Xtra", False), ("HNI Corporation", "", False), ("Samsung", "SAMSUNC tv", True),
    ("Barcode Scanner", "Scan for more Hotel Chocolat", False), ("Citibank", "citi", False)])
def test_a_logo_name_is_confirmed_only_by_its_own_distinctive_word(name, lettering, expected) -> None:
    assert google_vision.name_is_written(name, lettering) is expected


def test_an_appearance_ends_when_the_picture_is_known_to_have_changed() -> None:
    frames = [Frame(index=0, timestamp_s=0, path="", until_s=2), Frame(index=5, timestamp_s=10, path="")]
    assert [(r.start_s, r.end_s) for r in appearance_ranges([0], frames)] == [(0.0, 2.0)]


def test_landmark_reply_keeps_the_coordinates() -> None:
    frames = _frames(1)
    [item] = GoogleLandmarkProvider(_reader()).parse([_hit(0, frames, _reply("vision_landmark"), (640, 426))], frames)
    assert (item.label, item.finding_type) == ("Eiffel Tower", FindingType.LOCATION)
    assert item.attributes["lat"] == "48.85837" and item.attributes["lng"] == "2.29448"


def _picture(directory: Path) -> list[Frame]:
    """One frame with something in it (half black, half white), unlike a fade to black."""
    path = directory / "p.png"
    image = Image.new("RGB", (64, 48))
    image.paste((255, 255, 255), (0, 0, 32, 48))
    image.save(path)
    return [Frame(index=0, timestamp_s=0.0, path=str(path))]


def test_a_recorded_reply_with_only_similar_subjects_is_not_a_match(tmp_path: Path) -> None:
    web = _reply("vision_web")["webDetection"]
    copies = google_vision.copies_online(web)
    frames = _picture(tmp_path)
    items = GoogleWebProvider(None).parse([_hit(0, frames, {"webDetection": web})], frames)
    assert bool(items) == bool(web.get("fullMatchingImages"))
    for page, _ in copies:
        assert any(p["url"] == page and (p.get("fullMatchingImages") or p.get("partialMatchingImages"))
                   for p in web["pagesWithMatchingImages"])
    only_pages = {"webDetection": {"pagesWithMatchingImages": [{"url": "https://example.com/bed-sheets"}]}}
    assert GoogleWebProvider(None).parse([_hit(0, frames, only_pages)], frames) == []


def _copy(title: str = "Old photographs") -> dict:
    image = {"url": "https://example.com/1.jpg"}
    return {"webDetection": {"fullMatchingImages": [image], "bestGuessLabels": [{"label": "harbour"}],
                             "pagesWithMatchingImages": [{"url": "https://example.com/a", "pageTitle": title,
                                                          "fullMatchingImages": [image]}]}}


def test_a_true_copy_online_is_reported_with_its_page(tmp_path: Path) -> None:
    frames = _picture(tmp_path)
    [item] = GoogleWebProvider(None).parse([_hit(0, frames, _copy())], frames)
    assert item.finding_type is FindingType.ARTWORK and item.label == "harbour"
    assert "https://example.com/a" in [e.source_url for e in item.evidence]


def test_a_black_frame_and_the_programmes_own_publicity_are_not_artwork(tmp_path: Path) -> None:
    black, frames = _frames(1, directory=tmp_path), _picture(tmp_path)
    provider = GoogleWebProvider(None)
    provider.title = "Escape to the Country"
    assert provider.parse([_hit(0, black, _copy())], black) == []
    assert provider.parse([_hit(0, frames, _copy("Watch <b>Escape to the Country</b> online"))], frames) == []
    assert "publicity for this programme" in provider.notices[-1]


def test_a_match_on_a_stock_library_is_marked_archive(tmp_path: Path) -> None:
    frames = _picture(tmp_path)
    reply = {"webDetection": {"fullMatchingImages": [{"url": "https://www.gettyimages.co.uk/detail/1.jpg"}],
                              "webEntities": [{"description": "Crowd", "score": 0.8}]}}
    [item] = GoogleWebProvider(None).parse([_hit(0, frames, reply)], frames)
    assert item.attributes["likely_origin"] == "stock library" and item.attributes["material"] == "archive"
    assert item.label == "Crowd"


def test_no_matches_gives_nothing() -> None:
    frames = _frames(1)
    assert GoogleWebProvider(None).parse([_hit(0, frames, {"webDetection": {"webEntities": []}})], frames) == []
    assert GoogleWebProvider(None).parse([_hit(0, frames, {})], frames) == []


def test_text_reply_and_the_empty_reply_for_a_picture_with_no_text() -> None:
    frames = _frames(2)
    hits = [_hit(0, frames, _reply("vision_text_batch", 0)), _hit(1, frames, _reply("vision_text_batch", 1))]
    assert hits[1].reply == {}  # exactly what Google returned for the picture with no text
    [item] = GoogleTextProvider(None).parse(hits, frames)
    assert item.label == "Google" and item.finding_type is FindingType.IDENTIFIER
    assert item.confidence == google_vision.OCR_CONFIDENCE_NOT_REPORTED and "not reported" in item.evidence[0].detail
    [box] = item.boxes  # where it was read, so the reviewer can be shown it
    assert box.t_s == frames[0].timestamp_s and 0 < box.w < 1 and 0 < box.h < 1


@pytest.mark.parametrize(("text", "centre", "expected"), [
    ("St Mark's Primary School", 0.3, {"identifying": "school"}),
    ("Oakwood Academy", None, {"identifying": "school"}),
    ("Elm Road", 0.2, {"identifying": "street_sign"}),
    ("this way please", 0.2, {}),  # a word like "way" alone is not a street
    ("AB12 CDE", 0.2, {"identifying": "number_plate"}),
    ("Population: 52,000", 0.8, {"text_kind": "caption"}),
    ("Elm Road", 0.8, {"identifying": "street_sign", "text_kind": "caption"}),
])
def test_text_classification(text, centre, expected) -> None:
    assert classify_text(text, centre) == expected


# ---- calling the service

class Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.payloads = []

    def __call__(self, url, headers, body, timeout):
        payload = json.loads(body)
        self.payloads.append(payload)
        return 200, json.dumps(self.handler(payload)).encode()


def _provider(cls, handler):
    transport = Recorder(handler)
    return cls(GoogleApiClient("k", project="demo", transport=transport, sleep=lambda s: None)), transport


def test_frames_are_sent_in_requests_of_at_most_sixteen(tmp_path: Path) -> None:
    provider, transport = _provider(GoogleLogoProvider, lambda p: {"responses": [{} for _ in p["requests"]]})
    assert provider.analyse(_frames(40, directory=tmp_path)) == []
    assert [len(p["requests"]) for p in transport.payloads] == [MAX_IMAGES_PER_REQUEST, MAX_IMAGES_PER_REQUEST, 8]
    assert transport.payloads[0]["requests"][0]["features"] == [{"type": "LOGO_DETECTION"}]
    base64.b64decode(transport.payloads[0]["requests"][0]["image"]["content"], validate=True)


def test_a_request_is_split_when_the_pictures_would_be_too_big(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(google_vision, "MAX_REQUEST_IMAGE_BYTES", 1)  # every picture exceeds it
    provider, transport = _provider(GoogleLogoProvider, lambda p: {"responses": [{} for _ in p["requests"]]})
    provider.analyse(_frames(3, directory=tmp_path))
    assert [len(p["requests"]) for p in transport.payloads] == [1, 1, 1]


def test_a_rejected_picture_is_reported_not_silently_skipped(tmp_path: Path) -> None:
    def handler(payload):
        return {"responses": [{"error": {"code": 3, "message": "Bad image data."}}, {}]}
    provider, _ = _provider(GoogleTextProvider, handler)
    assert provider.analyse(_frames(2, directory=tmp_path)) == []
    assert provider.notices == ["On-screen text reading: Google could not analyse 1 of 2 frames "
                                "(Bad image data.) at 0:00; those frames were NOT checked."]


def test_a_failed_request_marks_its_frames_unchecked_and_does_not_stop_the_job(tmp_path: Path) -> None:
    def transport(url, headers, body, timeout):
        return 403, b'{"error": {"status": "PERMISSION_DENIED", "message": "API disabled"}}'

    provider = GoogleLandmarkProvider(GoogleApiClient("k", project="demo", transport=transport))
    assert provider.analyse(_frames(2, directory=tmp_path)) == []
    assert "2 of 2 frames" in provider.notices[0] and "PERMISSION_DENIED: API disabled" in provider.notices[0]


def test_notices_do_not_carry_over_between_jobs(tmp_path: Path) -> None:
    def ok(p):
        return {"responses": [{} for _ in p["requests"]]}

    provider, transport = _provider(GoogleLogoProvider, ok)
    provider.notices = ["stale"]
    provider.analyse(_frames(1, directory=tmp_path))
    assert provider.notices == []


def test_a_reply_with_the_wrong_number_of_answers_is_treated_as_a_failure(tmp_path: Path) -> None:
    provider, _ = _provider(GoogleLogoProvider, lambda p: {"responses": [{}]})
    provider.analyse(_frames(2, directory=tmp_path))
    assert "2 of 2 frames" in provider.notices[0] and "answered 1 of 2" in provider.notices[0]


def test_the_providers_declare_they_send_pictures_and_their_price_keys() -> None:
    keys = {c.price_key for c in (GoogleLogoProvider, GoogleLandmarkProvider, GoogleWebProvider, GoogleTextProvider)}
    assert keys == {"vision_logo", "vision_landmark", "vision_web", "vision_text"}
    providers = (GoogleLogoProvider, GoogleLandmarkProvider, GoogleWebProvider, GoogleTextProvider)
    assert all(c.sends_images for c in providers)


def test_a_picture_google_rejects_is_retried_once_re_saved_and_then_counts_as_checked(tmp_path: Path) -> None:
    calls: list[int] = []

    def handler(payload):
        calls.append(len(payload["requests"]))
        if len(calls) == 1:
            return {"responses": [{"error": {"code": 3, "message": "Bad image data."}}, {}]}
        return {"responses": [{"textAnnotations": []}]}  # the re-saved copy is accepted

    provider, _ = _provider(GoogleTextProvider, handler)
    provider.analyse(_frames(2, directory=tmp_path))
    assert calls == [2, 1] and provider.notices == []  # one batch, then one single-image retry


def test_failed_frames_are_named_by_their_time_in_the_programme(tmp_path: Path) -> None:
    def handler(payload):
        return {"responses": [{"error": {"code": 3, "message": "Bad image data."}} for _ in payload["requests"]]}

    provider, _ = _provider(GoogleLogoProvider, handler)
    provider.analyse(_frames(9, step=400.0, directory=tmp_path))  # 0:00, 6:40, 13:20 ... 53:20
    assert provider.notices == ["Logo detection: Google could not analyse 9 of 9 frames (Bad image data.) "
                                "at 0:00, 6:40, 13:20, 20:00, 26:40, 33:20 and 3 more; "
                                "those frames were NOT checked."]


def test_flags_are_not_treated_as_branding_and_are_named_in_a_notice(tmp_path: Path) -> None:
    def handler(payload):
        return {"responses": [{"logoAnnotations": [
            {"description": "Union Jack", "score": 0.73, "boundingPoly": {"vertices": []}},
            {"description": "Samsung", "score": 0.93, "boundingPoly": {"vertices": []}}]}]}

    provider, _ = _provider(GoogleLogoProvider, handler)
    items = provider.analyse(_frames(1, directory=tmp_path))
    assert [i.label for i in items] == ["Samsung"]
    assert provider.notices == ["Logo detection: flags were found but are not treated as branding: Union Jack."]


def test_landmark_items_say_which_detector_found_them(tmp_path: Path) -> None:
    provider, _ = _provider(GoogleLandmarkProvider, lambda p: {"responses": [{"landmarkAnnotations": [
        {"description": "Tower Bridge", "score": 0.9, "boundingPoly": {"vertices": []}}]}]})
    [item] = provider.analyse(_frames(1, directory=tmp_path))
    assert item.attributes["detector"] == "landmark"
