from unittest.mock import Mock

from flows.maijev.gui import server


def test_launch_sets_pythonutf8_in_subprocess_env(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(server, "PROCS", {})
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    popen = Mock(return_value=Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(server.subprocess, "Popen", popen)
    server.RUNS.mkdir()

    server._launch(server.RUNS / "job1", server.JobRequest(input="demo.mp4", mode="asr"))

    popen.assert_called_once()
    env = popen.call_args.kwargs["env"]
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["PYTHONUTF8"] == "1"
