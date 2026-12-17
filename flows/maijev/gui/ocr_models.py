"""Warm up the same PaddleX cache as the job process without blocking the GUI."""
import os
import subprocess
import sys
import threading
from importlib.util import find_spec
from pathlib import Path

from loguru import logger

ROOT = Path(__file__).resolve().parents[3]
MODELS = ("PP-OCRv6_medium_det_onnx", "PP-OCRv6_medium_rec_onnx")
_lock = threading.Lock()
_running = False
_error = ""


def _cached(name: str) -> bool:
    root = Path(os.getenv("PADDLE_PDX_CACHE_HOME", Path.home() / ".paddlex"))
    folder = root / "official_models" / name
    try:
        return all((folder / f).stat().st_size > 0 for f in ("inference.onnx", "inference.yml"))
    except OSError:
        return False


def status() -> dict:
    installed = all(find_spec(m) is not None for m in ("paddleocr", "onnxruntime"))
    count = sum(_cached(name) for name in MODELS)
    with _lock:
        return dict(api=bool(os.getenv("PADDLEOCR_TOKEN")), installed=installed,
                    count=count, total=len(MODELS), running=_running, error=_error,
                    ready=installed and count == len(MODELS) and not _running and not _error)


def _prepare():
    global _running, _error
    error = ""
    try:
        subprocess.run([sys.executable, "-m", "flows.maijev.ocr"], cwd=ROOT,
                       timeout=1800, check=True)
        if not all(_cached(name) for name in MODELS):
            raise RuntimeError("PaddleX cache incomplete")
    except Exception:
        logger.exception("PaddleOCR setup failed")
        error = "下载或加载失败，请检查网络、磁盘和启动窗口日志后重试。"
    finally:
        with _lock:
            _error, _running = error, False


def start() -> dict:
    global _running, _error
    current = status()
    if current["ready"] or not current["installed"]:
        return current
    with _lock:
        if not _running:
            _running, _error = True, ""
            threading.Thread(target=_prepare, daemon=True).start()
    return status()
