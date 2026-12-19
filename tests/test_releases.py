import json
from pathlib import Path

import pytest

from release_me.releases import ReleaseParseError, parse_releases


def test_parse_sample_csv(sample_releases: Path) -> None:
    records = parse_releases(sample_releases)
    assert len(records) == 6
    child = records[5]
    assert child.is_minor and child.consent_by == "parent"
    assert child.identification_allowed.value == "first_name"
    assert records[0].full_name == "Jane Smith" and records[0].age == 42 and records[0].signed
    assert records[2].signed is False
    assert records[3].release_type == "location" and records[3].age is None


def test_json_and_default_ids(tmp_path: Path) -> None:
    p = tmp_path / "r.json"
    p.write_text(json.dumps([{"full_name": "A B"}, {"full_name": "C D"}]))
    assert [r.release_id for r in parse_releases(p)] == ["R0001", "R0002"]


@pytest.mark.parametrize("body", ["release_id,full_name,age\nR1,A,abc\n",
                                  "release_id,full_name\nR1,A\nR1,B\n",
                                  "release_id,age\nR1,4\n"])
def test_invalid_csv_rejected(tmp_path: Path, body: str) -> None:
    p = tmp_path / "r.csv"
    p.write_text(body)
    with pytest.raises(ReleaseParseError):
        parse_releases(p)


def test_identification_level_normalised(tmp_path: Path) -> None:
    p = tmp_path / "r.csv"
    p.write_text("full_name,is_minor,identification_allowed\nA B,yes,First Name\n")
    r = parse_releases(p)[0]
    assert r.is_minor and r.identification_allowed.value == "first_name"
