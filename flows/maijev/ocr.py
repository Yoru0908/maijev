"""Built-in OCR for the sparse reference frames.

``recognize_frames`` turns the frames from ``frames.prepare_reference_frames``
into the same observation JSON that ``--ocr-json`` accepts, so Jev and the
pre-pass need no changes. Engines (ported from autoscreen), first available wins:

- ``paddle-api``   PaddleOCR hosted API, when ``PADDLEOCR_TOKEN`` is set;
- ``paddle-local`` the ``paddleocr`` package, when installed (ONNX, CPU).

Without any engine it returns None and the run goes on with the subtitle text.
Raw per-frame results are cached under ``ocr_cache/`` so a re-run never pays
for the same frame twice.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
import uuid
from importlib.util import find_spec
from pathlib import Path

from loguru import logger

from .frames import FrameAsset

MIN_SCORE = 0.3  # engine confidence; Jev and the pre-pass filter the rest
PADDLE_API = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
PADDLE_MODEL = "PP-OCRv6"
PADDLE_OPTIONS = {"useDocOrientationClassify": False, "useDocUnwarping": False,
                  "useTextlineOrientation": False}
POLL_SECONDS, POLL_ATTEMPTS = 2.0, 150

Lines = list[tuple[str, float]]


def engine() -> str | None:
    """Name of the OCR engine that would be used, or None."""
    choice = os.getenv("MAIJEV_OCR_ENGINE", "auto")
    if choice == "frames":
        return None
    if choice != "local" and os.environ.get("PADDLEOCR_TOKEN"):
        return "paddle-api"
    if choice == "api":
        raise RuntimeError("PADDLEOCR_TOKEN is required for hosted OCR")
    if find_spec("paddleocr") and find_spec("onnxruntime"):  # presence only; importing it takes seconds
        return "paddle-local"
    if choice == "local":
        raise RuntimeError("Install local OCR with uv sync --extra gui --extra ocr")
    return None


# --- engines: image path -> [(text, score)] ------------------------------------

_PADDLE = None


def prepare_local():
    global _PADDLE
    if _PADDLE is None:
        os.environ.setdefault("PADDLE_PDX_MODEL_SOURCE", "BOS")
        os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
        from paddleocr import PaddleOCR

        _PADDLE = PaddleOCR(
            text_detection_model_name="PP-OCRv6_medium_det",
            text_recognition_model_name="PP-OCRv6_medium_rec",
            engine="onnxruntime",
            engine_config={"providers": ["CPUExecutionProvider"]},
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
        )
    return _PADDLE


def _paddle_local(path: Path) -> Lines:
    return [(str(t), float(s)) for res in prepare_local().predict(str(path))
            for t, s in zip(res["rec_texts"], res["rec_scores"], strict=True)]


def _http(req: urllib.request.Request, timeout: float = 60) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _multipart(path: Path, fields: dict[str, str]) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in fields.items()]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                 f'filename="{path.name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()
                 + path.read_bytes() + b"\r\n")
    return b"".join(parts) + f"--{boundary}--\r\n".encode(), boundary


def _paddle_api(path: Path) -> Lines:
    auth = {"Authorization": f"Bearer {os.environ['PADDLEOCR_TOKEN']}"}
    body, boundary = _multipart(path, {"model": PADDLE_MODEL,
                                       "optionalPayload": json.dumps(PADDLE_OPTIONS)})
    job = json.loads(_http(urllib.request.Request(
        PADDLE_API, data=body, method="POST",
        headers={**auth, "Content-Type": f"multipart/form-data; boundary={boundary}"})))
    job_id = job["data"]["jobId"]
    for _ in range(POLL_ATTEMPTS):
        data = json.loads(_http(urllib.request.Request(f"{PADDLE_API}/{job_id}",
                                                       headers=auth)))["data"]
        if data["state"] == "done":
            jsonl = _http(urllib.request.Request(data["resultUrl"]["jsonUrl"]))
            return _parse_paddle(jsonl.decode("utf-8"))
        if data["state"] not in ("pending", "running"):
            raise RuntimeError(f"Paddle job {job_id}: {data['state']}")
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"Paddle job {job_id} still running")


def _parse_paddle(jsonl: str) -> Lines:
    lines: Lines = []
    for raw in jsonl.splitlines():
        if not raw.strip():
            continue
        row = json.loads(raw)
        if row.get("errorCode", 0) != 0:
            raise RuntimeError(f"Paddle errorCode {row['errorCode']}")
        for res in row["result"]["ocrResults"]:
            p = res["prunedResult"]
            lines += [(str(t), float(s))
                      for t, s in zip(p["rec_texts"], p["rec_scores"], strict=True)]
    return lines


ENGINES = {"paddle-api": _paddle_api, "paddle-local": _paddle_local}


# --- frames -> observation JSON -------------------------------------------------

def _frame_lines(name: str, frame: FrameAsset, cache: Path) -> Lines:
    hit = cache / f"{frame.path.stem}.{name}.json"
    if hit.is_file():
        return [tuple(x) for x in json.loads(hit.read_text(encoding="utf-8"))]
    lines = ENGINES[name](frame.path)
    cache.mkdir(parents=True, exist_ok=True)
    hit.write_text(json.dumps(lines, ensure_ascii=False), encoding="utf-8")
    return lines


def recognize_frames(frames: list[FrameAsset], out: Path) -> Path | None:
    """OCR ``frames`` into ``out`` (observation JSON); None when no engine exists."""
    name = engine()
    if name is None:
        logger.info("No OCR engine (PADDLEOCR_TOKEN or the paddleocr package) — "
                    "frames extracted only; the pre-pass uses the subtitle text")
        return None
    items, failed = [], 0
    for frame in frames:
        try:
            lines = _frame_lines(name, frame, out.parent / "ocr_cache")
        except Exception as exc:  # one bad frame must not stop the run
            failed += 1
            logger.warning(f"OCR skipped {frame.path.name}: {exc}")
            continue
        for i, (text, score) in enumerate(lines):
            if text.strip() and score >= MIN_SCORE:
                items.append({"item_id": f"ocr-{frame.timestamp_seconds:.1f}-{i}",
                              "text": text.strip(), "start": frame.timestamp_seconds,
                              "score": round(score, 3)})
    if frames and failed == len(frames):
        raise RuntimeError(f"OCR ({name}) failed on every frame; see the warnings above")
    out.write_text(json.dumps({"engine": name, "items": items}, ensure_ascii=False,
                              indent=2), encoding="utf-8")
    logger.info(f"OCR ({name}): {len(frames)} frames → {len(items)} lines → {out.name}")
    return out


if __name__ == "__main__":
    prepare_local()
