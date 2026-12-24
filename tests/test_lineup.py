"""Bars, the broadcast clock and black at the start of a master: found, read, and kept out of the scan."""

import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from release_me import media
from release_me.clock import Word, differences, read_clock, seconds_in
from release_me.lineup import LINEUP_MAX_S, find_lineup, is_bars
from release_me.models import ClockField, ShowData
from release_me.pipeline import run_pipeline
from release_me.providers import get_provider_set
from release_me.showdata import clock_note, file_facts, timecode_at
from release_me.summary import key_points

SIZE = (640, 360)


def _ffmpeg(*args: object) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *map(str, args)], check=True)


def _clock_pictures(folder: Path, seconds: int) -> None:
    for left in range(seconds):
        picture = Image.new("RGB", SIZE, (10, 10, 40))
        draw = ImageDraw.Draw(picture)
        draw.ellipse((380, 60, 600, 280), outline="white", width=4)
        draw.line((490, 170, 490 + 12 * left, 90), fill="white", width=6)
        draw.rectangle((30, 60, 300, 80), fill="white")
        picture.save(folder / f"clock{left:02d}.png")


@pytest.fixture(scope="module")
def parts(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("lineup")
    _clock_pictures(folder, 8)
    size = f"{SIZE[0]}x{SIZE[1]}"
    sources = {
        "bars": ["-f", "lavfi", "-i", f"pal75bars=s={size}:r=25:d=6"],
        "clock": ["-framerate", "1", "-i", folder / "clock%02d.png"],
        "black": ["-f", "lavfi", "-i", f"color=black:s={size}:r=25:d=3"],
        "show": ["-f", "lavfi", "-i", f"testsrc2=s={size}:r=25:d=6"],
    }
    for name, source in sources.items():
        _ffmpeg(*source, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-r", 25,
                folder / f"{name}.mp4")
    return {name: folder / f"{name}.mp4" for name in sources}


def _master(parts: dict[str, Path], out: Path, *names: str) -> Path:
    listing = out / "list.txt"
    listing.write_text("".join(f"file '{parts[n]}'\n" for n in names))
    video = out / "master.mp4"
    _ffmpeg("-f", "concat", "-safe", 0, "-i", listing, "-c", "copy", "-timecode", "09:59:43:00", video)
    return video


def _find(video: Path, out: Path):
    frames = media.extract_frames(video, out / "frames")
    return find_lineup(frames, media.black_spans(video, LINEUP_MAX_S))


@pytest.mark.parametrize("bars", ["pal75bars", "pal100bars", "smptebars", "smptehdbars"])
def test_every_standard_kind_of_bars_is_recognised(tmp_path: Path, bars: str) -> None:
    picture = tmp_path / "bars.jpg"
    _ffmpeg("-f", "lavfi", "-i", f"{bars}=s=1280x720", "-frames:v", 1, picture)
    assert is_bars(str(picture))
    with Image.open(picture) as opened:  # a company name laid over the middle, and an old 4:3 picture in a 16:9 frame
        named = opened.convert("RGB")
        ImageDraw.Draw(named).rectangle((400, 180, 900, 260), fill="black")
        boxed = Image.new("RGB", (1280, 720))
        boxed.paste(opened.resize((960, 720)), (160, 0))
    named.save(tmp_path / "named.jpg")
    boxed.save(tmp_path / "boxed.jpg")
    assert is_bars(str(tmp_path / "named.jpg")) and is_bars(str(tmp_path / "boxed.jpg"))


def test_a_colourful_picture_is_not_bars(tmp_path: Path) -> None:
    for name, source in (("test", "testsrc2=s=640x360"), ("rainbow", "rgbtestsrc=s=640x360"),
                         ("fade", "gradients=s=640x360:c0=red:c1=blue:nb_colors=2")):
        picture = tmp_path / f"{name}.jpg"
        _ffmpeg("-f", "lavfi", "-i", source, "-frames:v", 1, picture)
        assert not is_bars(str(picture)), name


def test_bars_clock_and_black_are_found_to_the_frame(parts, tmp_path) -> None:
    found = _find(_master(parts, tmp_path, "bars", "clock", "black", "show"), tmp_path)
    assert found.bars.start_s == pytest.approx(0, abs=0.1) and found.bars.end_s == pytest.approx(6, abs=0.1)
    assert found.clock.start_s == pytest.approx(6, abs=0.1) and found.clock.end_s == pytest.approx(14, abs=0.1)
    assert found.start_after_clock_s == pytest.approx(17, abs=0.05) and found.black_after_clock


def test_either_of_them_can_be_missing(parts, tmp_path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    no_clock = _find(_master(parts, tmp_path / "a", "bars", "black", "show"), tmp_path / "a")
    assert no_clock.clock is None and no_clock.start_without_clock_s == pytest.approx(9, abs=0.05)
    no_bars = _find(_master(parts, tmp_path / "b", "clock", "black", "show"), tmp_path / "b")
    assert no_bars.bars is None and no_bars.start_after_clock_s == pytest.approx(11, abs=0.05)
    assert no_bars.start_without_clock_s == 0  # if it turns out not to be a clock, nothing is left out


def test_a_still_opening_with_no_black_after_it_is_the_programme(parts, tmp_path) -> None:
    assert _find(_master(parts, tmp_path, "clock", "show"), tmp_path) is None


def _words(*lines: tuple[float, float, str], height: float = 0.04) -> list[Word]:
    """Each line of words from (x, y), in letters of one width."""
    out = []
    for x, y, text in lines:
        for word in text.split():
            width = 0.012 * len(word)
            out.append(Word(word, x, y, x + width, y + height))
            x += width + 0.01
    return out


def _read(*lines: tuple[float, float, str]) -> tuple[dict[str, str], list[str]]:
    fields, other = read_clock(_words(*lines), 16 / 9)
    return {f.label: f.value for f in fields}, other


def test_labels_with_colons_in_two_columns() -> None:
    fields, other = _read((.05, .1, "PROGRAMME:"), (.4, .1, "Escape to the Country"),
                          (.05, .2, "EPISODE:"), (.4, .2, "5"), (.05, .3, "PROG NO:"), (.4, .3, "ABCD123E / 01"),
                          (.05, .4, "DURATION:"), (.4, .4, "00:44:30"),
                          (.8, .6, "7"), (.05, .9, "NOT FOR TRANSMISSION"))
    assert fields == {"Programme": "Escape to the Country", "Episode": "5", "Programme number": "ABCD123E/01",
                      "Running time": "00:44:30"}
    assert other == ["NOT FOR TRANSMISSION"]  # the countdown's 7 is not a detail of the show


def test_labels_without_colons_and_labels_above_their_values() -> None:
    fields, _ = _read((.05, .1, "Title Fight Night"), (.05, .2, "Series 11 Episode 5"), (.05, .3, "Part 1 of 4"))
    assert fields == {"Programme": "Fight Night", "Series": "11", "Episode": "5", "Part": "1 of 4"}
    fields, _ = _read((.1, .1, "PROGRAMME TITLE"), (.6, .1, "VERSION"), (.1, .2, "Market Day"), (.6, .2, "2"))
    assert fields == {"Programme": "Market Day", "Version": "2"}


def test_words_with_no_label_are_kept_as_written() -> None:
    fields, other = _read((.1, .1, "THE SHOW MUST GO ON"), (.1, .3, "XYZ987/01"))
    assert fields == {} and other == ["THE SHOW MUST GO ON", "XYZ987/01"]


@pytest.mark.parametrize(("text", "seconds"), [("00:44:30", 2670), ("00:44:30:12", 2670), ("44:30", 2670),
                                               ("44'30\"", 2670), ("45 min", 2700), ("44m 30s", 2670),
                                               ("to be confirmed", None)])
def test_running_times_as_people_write_them(text: str, seconds: float | None) -> None:
    assert seconds_in(text) == seconds


def _show(**fields: str) -> ShowData:
    return ShowData(programme_start_s=30,
                    fields=[ClockField(label=k.replace("_", " "), value=v) for k, v in fields.items()])


def test_a_clock_that_disagrees_is_pointed_out() -> None:
    show = _show(Programme="Escape to the Country", Series="21", Episode="32", Running_time="00:44:30")
    assert differences(show, "Episode 32", "Escape to the Country, Series 21", 2700) == []
    wrong = differences(show, "Episode 5", "Market Day, Series 21", 1830)
    assert len(wrong) == 3
    assert "Escape to the Country" in wrong[0] and "episode 32" in wrong[1] and "00:30:00" in wrong[2]


def test_one_part_of_several_is_not_told_off_for_its_length() -> None:
    assert differences(_show(Part="1 of 4", Running_time="00:44:30"), "Market Day", None, 700) == []


def test_timecode_is_only_worked_out_where_it_is_exact() -> None:
    assert timecode_at("09:59:27:00", 33.0, 25.0) == "10:00:00:00"
    assert timecode_at("09:59:27;00", 33.0, 25.0) is None and timecode_at("09:59:27:00", 33.0, 29.97) is None
    assert timecode_at(None, 33.0, 25.0) is None


def _scan(video: Path, out: Path, read_words, title: str = "Episode 5", nobody: bool = False):
    providers = get_provider_set("mock")
    providers.read_words = read_words
    looked_at: list[float] = []
    analyse = providers.faces.analyse

    def spy(frames, releases):
        looked_at.extend(f.timestamp_s for f in frames)
        return [] if nobody else analyse(frames, releases)

    providers.faces.analyse = spy  # type: ignore[method-assign]
    report = run_pipeline(job_id="t", title=title, video=video, work_dir=out, releases=[], providers=providers,
                          scene_threshold=0.15, allow_public_figures=False, budget_usd=6.0, series="Market Day")
    return report, looked_at


CLOCK = _words((.05, .1, "PROGRAMME:"), (.4, .1, "Market Day"), (.05, .2, "EPISODE:"), (.4, .2, "6"))


def test_the_scan_leaves_out_the_line_up_and_reports_what_the_clock_says(parts, tmp_path) -> None:
    video = _master(parts, tmp_path, "bars", "clock", "black", "show")
    report, looked_at = _scan(video, tmp_path, lambda _: (CLOCK, 16 / 9))
    show = report.show_data
    assert {f.label: f.value for f in show.fields} == {"Programme": "Market Day", "Episode": "6"}
    assert show.programme_start_s == pytest.approx(17, abs=0.05)
    assert min(looked_at) >= 5.9  # bars were never looked at for faces
    assert len(report.frame_times) == report.frames_sampled == len(list((tmp_path / "frames").glob("*.jpg")))
    assert show.differences == ["The clock says episode 6, but this scan was entered as episode 5."]
    assert show.differences[0] in [p.text for p in key_points(report)]
    facts = dict(file_facts(report))
    assert facts["Programme starts"] == "00:00:17 into the file, timecode 10:00:00:00"
    assert facts["Programme runs"] in ("00:00:05", "00:00:06") and clock_note(report) is None


def test_a_still_opening_that_does_not_read_like_a_clock_stays_in_the_programme(parts, tmp_path) -> None:
    video = _master(parts, tmp_path, "clock", "black", "show")
    report, _ = _scan(video, tmp_path, lambda _: (_words((.1, .1, "A film by Example")), 16 / 9))
    assert report.show_data.clock is None and report.show_data.programme_start_s == 0
    assert "no broadcast clock" in clock_note(report)


def test_a_clock_in_its_place_counts_even_when_it_cannot_be_read(parts, tmp_path) -> None:
    video = _master(parts, tmp_path, "bars", "clock", "black", "show")
    report, _ = _scan(video, tmp_path, None, nobody=True)
    assert report.show_data.clock is not None and "not read" in clock_note(report)


def test_a_programme_with_no_line_up_is_scanned_from_its_first_frame(sample_video, tmp_path) -> None:
    report, looked_at = _scan(sample_video, tmp_path, None)
    assert report.show_data == ShowData() and min(looked_at) == report.frame_times[0]
