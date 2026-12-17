"""Built-in OCR of the reference frames (no network, no paddleocr needed)."""
import json
from pathlib import Path

import pytest

from flows.maijev import ocr
from flows.maijev.frames import FrameAsset
from flows.maijev.jev import load_ocr_items


@pytest.fixture
def frames(tmp_path) -> list[FrameAsset]:
    out = []
    for ts in (3.0, 120.0):
        p = tmp_path / "reference_frames" / "frames" / f"frame_{ts:010.3f}_768.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"jpg")
        out.append(FrameAsset(ts, p))
    return out


def test_engine_prefers_the_token_then_the_local_package(monkeypatch):
    monkeypatch.setenv("PADDLEOCR_TOKEN", "t")
    assert ocr.engine() == "paddle-api"
    monkeypatch.delenv("PADDLEOCR_TOKEN")
    monkeypatch.setattr(ocr, "find_spec", lambda name: object())
    assert ocr.engine() == "paddle-local"
    monkeypatch.setattr(ocr, "find_spec", lambda name: None)
    assert ocr.engine() is None


def test_frames_become_ocr_json_that_jev_accepts(monkeypatch, tmp_path, frames):
    calls = []

    def fake(path: Path):
        calls.append(path.name)
        return [("山川宇衣", 0.99), ("  ", 0.9), ("π", 0.1)]

    monkeypatch.setattr(ocr, "engine", lambda: "paddle-local")
    monkeypatch.setitem(ocr.ENGINES, "paddle-local", fake)
    out = ocr.recognize_frames(frames, tmp_path / "ocr.json")
    items = load_ocr_items(out)
    assert [(i.text, i.start) for i in items] == [("山川宇衣", 3.0), ("山川宇衣", 120.0)]
    # Second run reads the per-frame cache: a paid API frame is never re-sent.
    ocr.recognize_frames(frames, tmp_path / "ocr.json")
    assert len(calls) == 2


def test_no_engine_skips_without_writing(monkeypatch, tmp_path, frames):
    monkeypatch.setattr(ocr, "engine", lambda: None)
    assert ocr.recognize_frames(frames, tmp_path / "ocr.json") is None
    assert not (tmp_path / "ocr.json").exists()


def test_one_bad_frame_is_skipped_but_all_bad_fails(monkeypatch, tmp_path, frames):
    monkeypatch.setattr(ocr, "engine", lambda: "paddle-api")

    def flaky(path: Path):
        if "000003.000" in path.name:
            raise RuntimeError("boom")
        return [("さとう宗幸", 1.0)]

    monkeypatch.setitem(ocr.ENGINES, "paddle-api", flaky)
    out = ocr.recognize_frames(frames, tmp_path / "ocr.json")
    assert [i["text"] for i in json.loads(out.read_text())["items"]] == ["さとう宗幸"]

    def broken(path: Path):
        raise RuntimeError("401")

    monkeypatch.setitem(ocr.ENGINES, "paddle-api", broken)
    with pytest.raises(RuntimeError, match="every frame"):
        ocr.recognize_frames(frames, tmp_path / "other" / "ocr.json")


def test_parse_paddle_jsonl():
    row = {"errorCode": 0, "result": {"ocrResults": [{"prunedResult": {
        "rec_texts": ["東北", "ココから"], "rec_scores": [0.99, 0.9], "rec_polys": [[], []]}}]}}
    assert ocr._parse_paddle(json.dumps(row) + "\n\n") == [("東北", 0.99), ("ココから", 0.9)]
    with pytest.raises(RuntimeError):
        ocr._parse_paddle(json.dumps({"errorCode": 3}))


def test_paddle_api_submits_polls_and_downloads(monkeypatch, tmp_path):
    monkeypatch.setenv("PADDLEOCR_TOKEN", "secret")
    monkeypatch.setattr(ocr.time, "sleep", lambda s: None)
    img = tmp_path / "f.jpg"
    img.write_bytes(b"\xff\xd8jpg")
    row = {"result": {"ocrResults": [{"prunedResult": {"rec_texts": ["宮城"], "rec_scores": [0.8]}}]}}
    replies = iter([
        {"data": {"jobId": "j1"}},
        {"data": {"state": "running"}},
        {"data": {"state": "done", "resultUrl": {"jsonUrl": "https://cdn/x.jsonl"}}},
    ])
    seen = []

    def fake_http(req, timeout=60):
        seen.append((req.get_method(), req.full_url, req.get_header("Authorization")))
        if req.full_url == "https://cdn/x.jsonl":
            return json.dumps(row).encode()
        return json.dumps(next(replies)).encode()

    monkeypatch.setattr(ocr, "_http", fake_http)
    assert ocr._paddle_api(img) == [("宮城", 0.8)]
    assert seen[0] == ("POST", ocr.PADDLE_API, "Bearer secret")
    assert seen[1][1] == f"{ocr.PADDLE_API}/j1"
    assert seen[-1] == ("GET", "https://cdn/x.jsonl", None)  # token never sent to the CDN


def test_local_never_sends_frames_to_api(monkeypatch):
    monkeypatch.setenv("PADDLEOCR_TOKEN", "token")
    monkeypatch.setenv("MAIJEV_OCR_ENGINE", "local")
    monkeypatch.setattr(ocr, "find_spec", lambda name: object())
    assert ocr.engine() == "paddle-local"
    monkeypatch.setattr(ocr, "find_spec", lambda name: None)
    with pytest.raises(RuntimeError):
        ocr.engine()
    monkeypatch.setenv("MAIJEV_OCR_ENGINE", "frames")
    assert ocr.engine() is None
    monkeypatch.setenv("MAIJEV_OCR_ENGINE", "api")
    monkeypatch.delenv("PADDLEOCR_TOKEN")
    with pytest.raises(RuntimeError):
        ocr.engine()
