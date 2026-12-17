from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from flows.maijev.gui import ocr_models as models, server


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("PADDLE_PDX_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv("PADDLEOCR_TOKEN", raising=False)
    monkeypatch.setattr(models, "find_spec", lambda _: True)
    monkeypatch.setattr(models, "_running", False)
    monkeypatch.setattr(models, "_error", "")


def test_progress_and_repeat_click(tmp_path, monkeypatch):
    thread = Mock()
    monkeypatch.setattr(models.threading, "Thread", thread)
    assert models.start()["running"]
    assert models.start()["running"]
    thread.assert_called_once()
    for i, name in enumerate(models.MODELS):
        folder = tmp_path / "official_models" / name
        folder.mkdir(parents=True)
        (folder / "inference.yml").write_text("config")
        assert models.status()["count"] == i
        (folder / "inference.onnx").write_bytes(b"weights")
    assert not models.status()["ready"]
    monkeypatch.setattr(models.subprocess, "run", Mock())
    models._prepare()
    assert models.start()["ready"]
    thread.assert_called_once()


def test_failed_download_can_retry(monkeypatch):
    monkeypatch.setattr(models.subprocess, "run", Mock(side_effect=OSError))
    models._prepare()
    assert models.status()["error"] and not models.status()["running"]
    monkeypatch.setattr(models.threading, "Thread", Mock())
    assert models.start()["running"]
    assert not models.status()["error"]


def test_missing_package_does_not_launch(monkeypatch):
    monkeypatch.setattr(models, "find_spec", lambda _: None)
    assert not models.start()["running"]


def test_check_engine_before_spending_on_asr(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "PROCS", {})
    for engine in ("local", "api"):
        with pytest.raises(HTTPException) as err:
            server._launch(tmp_path, server.JobRequest(
                input="v.mp4", extract_frames=True, ocr_engine=engine))
        assert err.value.status_code == 400
    assert server.JobRequest(input="v.mp4", extract_frames=True).ocr_engine == "frames"


def test_api_launch_keeps_token_out_of_job(tmp_path, monkeypatch):
    monkeypatch.setenv("PADDLEOCR_TOKEN", "test-secret")
    monkeypatch.setattr(server, "PROCS", {})
    proc = Mock()
    monkeypatch.setattr(server.subprocess, "Popen", proc)
    server._launch(tmp_path, server.JobRequest(
        input="v.mp4", mode="asr", extract_frames=True, ocr_engine="api"))
    assert "--extract-frames" in proc.call_args.args[0]
    assert proc.call_args.kwargs["env"]["MAIJEV_OCR_ENGINE"] == "api"
    assert "test-secret" not in (tmp_path / "job.json").read_text()
