"""Offline tests. No YouTube access, user files or model downloads required."""
import time
from pathlib import Path
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
import server


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=abcdefghijk&list=ignored",
    "youtu.be/abcdefghijk?t=30", "https://m.youtube.com/shorts/abcdefghijk",
    "youtube.com/embed/abcdefghijk",
])
def test_video_url(url):
    assert server.video_id(url) == "abcdefghijk"


@pytest.mark.parametrize("url", [
    "file:///tmp/recording", "http://localhost/watch?v=abcdefghijk",
    "https://youtube.com.example.org/watch?v=abcdefghijk", "youtube.com/playlist?list=abcdefghijk",
    "https://youtu.be/abc", "https://www.youtube.com/watch?v=a%0Aabcdefghij",
])
def test_bad_url(url):
    with pytest.raises(HTTPException):
        server.video_id(url)


def test_clip_flow(monkeypatch):
    calls = []
    def inspect(key):
        return dict(title="Talk", author="Speaker", duration=1800, key=key, stream="private")
    def extract(video, selection, path):
        calls.append((selection.start, selection.seconds))
    def process(source, mode, fmt, folder, report, web):
        assert web and mode == "off"
        output = Path(folder)/("export."+fmt)
        output.write_bytes(b"test download")
        return output, False
    monkeypatch.setattr(server, "inspect_video", inspect)
    monkeypatch.setattr(server, "extract", extract)
    monkeypatch.setattr(server.audio, "process", process)
    monkeypatch.setattr(server, "PASSWORD", "example-only")
    with TestClient(server.app) as client:
        assert client.get("/").status_code == 401
        assert client.get("/health").status_code == 200
        client.auth = ("clip", "example-only")
        assert client.get("/").status_code == 200
        data = client.post("/api/video", json={"url":"https://youtu.be/abcdefghijk"}).json()
        assert "stream" not in data and data["duration"] == 1800
        clip = dict(token=data["token"], start=270, seconds=150, mode="off", format="mp3")
        for update in [dict(start=-1), dict(seconds=0), dict(start=1700), dict(seconds=1.5),
                       dict(token="f"*32), dict(format="exe"), dict(mode="unknown")]:
            assert client.post("/api/clip", json=clip|update).status_code >= 400
        job = client.post("/api/clip", json=clip)
        assert job.status_code == 202
        key = job.json()["id"]
        url = "/api/jobs/" + key
        for _ in range(50):
            if client.get(url).json()["state"] == "ready":
                break
            time.sleep(.02)
        assert calls == [(270,150)]
        response = client.get(url+"/file")
        assert response.content == b"test download"
        assert client.get(url+"/file?inline=true", headers={"Range":"bytes=0-3"}).content == b"test"
        server.JOBS[key]["expires"] = 0
        server.expire()
        assert client.get(url).status_code == 404
