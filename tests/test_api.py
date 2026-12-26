import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from release_me import api, work_order
from release_me.api import create_app
from release_me.config import Settings
from release_me.providers.base import ProviderSet


def _client(tmp_path: Path) -> TestClient:
    settings = Settings.from_env()
    settings = Settings(**{**settings.__dict__, "data_dir": tmp_path})
    return TestClient(create_app(settings))


def test_full_flow(tmp_path: Path, sample_video: Path, sample_releases: Path) -> None:
    client = _client(tmp_path)
    with sample_video.open("rb") as v, sample_releases.open("rb") as r:
        resp = client.post("/api/jobs", data={"title": "Market Day"},
                           files={"video": ("show.mp4", v, "video/mp4"),
                                  "releases": ("releases.csv", r, "text/csv")})
    assert resp.status_code == 201, resp.text
    job = resp.json()
    assert job["status"] == "awaiting_payment"
    assert job["quote_pence"] == 50  # 6 s -> one started minute at 50p
    assert job["quality"]["status"] == "low"  # the 6 s sample is a tiny, heavily compressed clip

    # TestClient runs background tasks before returning the response.
    resp = client.post(f"/api/jobs/{job['job_id']}/checkout")
    assert resp.status_code == 200 and resp.json()["paid"] is True
    status = client.get(f"/api/jobs/{job['job_id']}").json()
    assert status["status"] == "complete", status
    job_dir = tmp_path / "jobs" / job["job_id"]
    assert not list(job_dir.glob("source.*"))  # master deleted after processing
    assert list((job_dir / "frames").glob("*.jpg"))  # frames kept for the report

    report = client.get(f"/api/jobs/{job['job_id']}/report").json()
    assert report["title"] == "Market Day" and report["findings"]
    assert any(n.startswith("Upload quality: Bitrate") for n in report["notices"])
    assert report["cost"]["total_usd"] <= report["cost"]["budget_usd"] == 6.0
    page = client.get(f"/jobs/{job['job_id']}/report")
    assert page.status_code == 200 and "Market Day" in page.text
    assert client.get(f"/api/jobs/{job['job_id']}/frames/0").headers["content-type"] == "image/jpeg"

    blur = client.get(f"/api/jobs/{job['job_id']}/redactions").json()
    assert blur["rows"] and blur["fps"] == 25 and blur["timecode_supported"] is True
    csv_resp = client.get(f"/api/jobs/{job['job_id']}/redactions.csv")
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert "attachment" in csv_resp.headers["content-disposition"]
    assert csv_resp.text.startswith('"finding_id","type"')
    assert f"/api/jobs/{job['job_id']}/redactions.csv" in page.text
    assert client.post(f"/api/jobs/{job['job_id']}/checkout").status_code == 409


def _uploaded(client: TestClient, video: Path) -> dict:
    with video.open("rb") as v:
        return client.post("/api/jobs", data={"title": "Show"}, files={"video": ("ep.mp4", v, "video/mp4")}).json()


@pytest.mark.parametrize(("sent", "bought", "pence"), [(None, False, 50), ("false", False, 50), ("true", True, 75)])
def test_facts_are_checked_only_when_bought(tmp_path: Path, sample_video: Path, sent: str | None,
                                            bought: bool, pence: int) -> None:
    client = _client(tmp_path)
    job = _uploaded(client, sample_video)
    assert (job["quote_pence"], job["fact_check"]) == (50, False)  # priced without the extra until it is chosen
    resp = client.post(f"/api/jobs/{job['job_id']}/checkout", data={"fact_check": sent} if sent else None)
    assert resp.status_code == 200, resp.text
    done = client.get(f"/api/jobs/{job['job_id']}").json()
    assert (done["status"], done["fact_check"], done["quote_pence"]) == ("complete", bought, pence)
    report = client.get(f"/api/jobs/{job['job_id']}/report").json()
    assert any(f["finding_type"] == "fact" for f in report["findings"]) is bought
    assert any("fact checking was not ordered" in n for n in report["notices"]) is not bought
    assert any(line["key"] == "gemini_input" and line["quantity"] for line in report["cost"]["lines"]) is bought


def test_fact_checking_is_never_sold_where_it_cannot_be_done(tmp_path: Path, sample_video: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    real = api.get_provider_set

    def without_facts(*args: object) -> ProviderSet:
        providers = real(*args)
        providers.facts = None
        return providers

    monkeypatch.setattr(api, "get_provider_set", without_facts)
    client = _client(tmp_path)
    job = _uploaded(client, sample_video)
    refused = client.post(f"/api/jobs/{job['job_id']}/checkout", data={"fact_check": "true"})
    assert refused.status_code == 422 and "not available" in refused.json()["detail"]
    left = client.get(f"/api/jobs/{job['job_id']}").json()
    assert (left["status"], left["quote_pence"]) == ("awaiting_payment", 50)
    assert client.post(f"/api/jobs/{job['job_id']}/checkout").status_code == 200


def test_rejects_bad_inputs(tmp_path: Path) -> None:
    client = _client(tmp_path)
    resp = client.post("/api/jobs", data={"title": "x"},
                       files={"video": ("evil.exe", b"MZ", "application/octet-stream")})
    assert resp.status_code == 415
    resp = client.post("/api/jobs", data={"title": "x"},
                       files={"video": ("fake.mp4", b"not video", "video/mp4")})
    assert resp.status_code == 422
    assert not any((tmp_path / "jobs").iterdir())  # failed uploads cleaned up
    assert client.get("/api/jobs/not-a-uuid").status_code == 404
    assert client.get("/api/jobs/00000000-0000-0000-0000-000000000000").status_code == 404


def test_series_endpoint(tmp_path: Path, sample_video: Path) -> None:
    client = _client(tmp_path)
    for i, tx in enumerate(["2027-01-04", "2027-01-04"]):
        with sample_video.open("rb") as v:
            job = client.post("/api/jobs", data={"title": f"Ep {i + 1}", "series": "Market Day",
                                                 "transmission_date": tx},
                              files={"video": ("ep.mp4", v, "video/mp4")}).json()
        client.post(f"/api/jobs/{job['job_id']}/checkout")
    data = client.get("/api/series", params={"name": "Market Day"}).json()
    assert len(data["episodes"]) == 2
    brand = next(b for b in data["brands"] if b["label"] == "Example Cola")
    assert {f["rule_id"] for f in brand["flags"]} == {"BRD-08"}  # 2 programmes, same day
    page = client.get("/series", params={"name": "Market Day"})
    assert page.status_code == 200 and "Example Cola" in page.text
    assert client.get("/api/series", params={"name": "Unknown"}).status_code == 404


def test_bad_transmission_date_rejected(tmp_path: Path, sample_video: Path) -> None:
    client = _client(tmp_path)
    with sample_video.open("rb") as v:
        resp = client.post("/api/jobs", data={"title": "x", "transmission_date": "04/01/2027"},
                           files={"video": ("ep.mp4", v, "video/mp4")})
    assert resp.status_code == 422


def test_default_upload_cap_is_sixteen_gigabytes(monkeypatch: pytest.MonkeyPatch) -> None:
    # 3 hours at the recommended 10 Mbps is 13.5 GB (45 minutes is 3.4 GB), so the earlier 3 GB
    # cap could not hold a programme at the quality the tick asks for. 16 GB leaves headroom.
    monkeypatch.delenv("RELEASE_ME_MAX_UPLOAD_MB", raising=False)
    assert Settings.from_env().max_upload_bytes == 16 * 1024**3


def test_video_over_the_upload_cap_is_rejected_and_cleaned_up(tmp_path: Path) -> None:
    settings = Settings(**{**Settings.from_env().__dict__, "data_dir": tmp_path,
                           "max_upload_bytes": 1024})
    client = TestClient(create_app(settings))
    resp = client.post("/api/jobs", data={"title": "x"},
                       files={"video": ("big.mp4", b"x" * 2048, "video/mp4")})
    assert resp.status_code == 413
    jobs = tmp_path / "jobs"
    assert not jobs.exists() or not any(jobs.iterdir())


def test_two_scans_never_run_at_the_same_time(tmp_path: Path, sample_video: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """The analysers are shared and remember the scan in hand, so a second scan waits for the first."""
    running, most_at_once, real = [], [], work_order.run_pipeline

    def watched(**kwargs):
        running.append(kwargs["job_id"])
        most_at_once.append(len(running))
        time.sleep(0.3)  # long enough for the other scan to have started, were it allowed to
        try:
            return real(**kwargs)
        finally:
            running.remove(kwargs["job_id"])

    monkeypatch.setattr(work_order, "run_pipeline", watched)
    with _client(tmp_path) as client:
        jobs = []
        for title in ("One", "Two"):
            with sample_video.open("rb") as video:
                jobs.append(client.post("/api/jobs", data={"title": title},
                                        files={"video": ("ep.mp4", video, "video/mp4")}).json()["job_id"])
        starts = [threading.Thread(target=client.post, args=(f"/api/jobs/{job}/checkout",)) for job in jobs]
        for start in starts:
            start.start()
        for start in starts:
            start.join(timeout=60)
        assert [client.get(f"/api/jobs/{job}").json()["status"] for job in jobs] == ["complete", "complete"]
    assert most_at_once == [1, 1]
