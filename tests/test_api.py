from pathlib import Path

from fastapi.testclient import TestClient

from release_me.api import create_app
from release_me.config import Settings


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
    assert job["quote_pence"] == 150  # 6 s -> 1 started minute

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
    assert report["cost"]["total_usd"] <= report["cost"]["budget_usd"] == 6.0
    page = client.get(f"/jobs/{job['job_id']}/report")
    assert page.status_code == 200 and "Market Day" in page.text
    assert client.get(f"/api/jobs/{job['job_id']}/frames/0").headers["content-type"] == "image/jpeg"
    assert client.post(f"/api/jobs/{job['job_id']}/checkout").status_code == 409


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
