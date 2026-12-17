"""End-to-end MAI-Transcribe-2 pipeline: video/audio → SRT.

    python -m flows.maijev.pipeline <input> <work_dir> [--srt out.srt]
        [--llm-segment] [--translate]

Stages (all resumable — chunk JSONs and wav slices are cached):
    1. extract   input → work_dir/audio.wav (16kHz mono PCM)
    2. chunk     silence-aligned ~5min slices → work_dir/chunks/
    3. transcribe per-chunk API calls → chunks/chunk_XX.wav.json
    4. merge     → work_dir/asr.json (ElevenLabs-shaped payload)
    5. srt       → work_dir/out.srt via services.elevenlabs.srt_builder
    6. llm       (optional) LLM merge → out_llm_ja.srt;
                 --translate adds out_zh.srt; --bilingual first has Gemini
                 correct the Japanese against the audio, then adds
                 out_ja_zh.srt (bilingual) and ja_corrections.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

# Allow running as `python -m flows.maijev.pipeline` from repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.elevenlabs.srt_builder import (  # noqa: E402
    SrtFormatOptions,
    _build_utterances,
    _extract_tokens,
    convert_payload_to_srt,
)

from .chunker import (  # noqa: E402
    extract_audio, make_chunks, probe_duration, write_manifest,
)
from .merge import merge_chunks  # noqa: E402
from .transcriber import transcribe_chunk  # noqa: E402
from .llm import (  # noqa: E402
    SUPPORTED_MODELS, check_audio_model, check_model, resolve_model, validate_model,
)
from . import glossary  # noqa: E402
from .correct import correct_lines, correct_model  # noqa: E402
from .version import describe  # noqa: E402
from .jev import JevClient, load_ocr_items, render_context  # noqa: E402
from .frames import prepare_reference_frames  # noqa: E402
from .segment_llm import parse_gap  # noqa: E402


def run(
    input_path: Path | str,
    work_dir: Path,
    srt_path: Path | None = None,
    phrases: list[str] | None = None,
    llm_segment: bool = False,
    translate: bool = False,
    ocr_json: Path | None = None,
    extract_frames: bool = False,
    prepass: bool = False,
    bilingual: bool = False,
) -> Path:
    logger.info(f"maijev {describe()}")
    translate = translate or bilingual
    if llm_segment or translate:
        check_model(resolve_model("SEGMENT_MODEL"))
        if translate:
            check_model(resolve_model("TRANSLATE_MODEL"))
            if prepass or ocr_json or (extract_frames and os.getenv("MAIJEV_OCR_ENGINE") != "frames"):
                check_model(os.environ.get("PREPASS_MODEL") or resolve_model("TRANSLATE_MODEL"))
        if bilingual:
            check_audio_model(correct_model())
    work_dir.mkdir(parents=True, exist_ok=True)
    run_t0 = time.perf_counter()
    timings: dict[str, float] = {}
    failed: list[str] = []  # audio-correction segments that got no answer

    # 0. resolve input: a missing local path is treated as a remote source
    #    (Bilibili BV… / TVer ep… / Abema 90-…_s…_p… / YouTube v=… or URL)
    #    and downloaded (Bilibili via its player API, the rest via yt-dlp);
    #    TVer/Abema cast metadata is collected here for the pre-pass.
    input_path = Path(input_path)
    talents: list[str] = []
    if not input_path.exists():
        from .source import download_video, fetch_talents, resolve_source

        source = resolve_source(str(input_path))
        dl_t0 = time.perf_counter()
        input_path = download_video(source, work_dir / "download")
        timings["download_seconds"] = time.perf_counter() - dl_t0
        talents = fetch_talents(source)
        (work_dir / "source_meta.json").write_text(
            json.dumps(
                {
                    "video_id": source.video_id,
                    "platform": source.platform,
                    "url": source.url,
                    "talents": talents,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    wav_path = work_dir / "audio.wav"
    asr_path = work_dir / "asr.json"
    srt_path = srt_path or work_dir / "out.srt"
    result_path = srt_path

    # 1. extract
    asr_t0 = time.perf_counter()
    if not wav_path.exists():
        extract_audio(input_path, wav_path)
    total = probe_duration(wav_path)
    logger.info(f"Audio duration: {total:.1f}s")

    # 2. chunk
    chunks_dir = work_dir / "chunks"
    chunks = make_chunks(wav_path, chunks_dir, total)
    write_manifest(chunks, chunks_dir / "manifest.json")

    # 3. transcribe (cached per chunk)
    responses = []
    for chunk in chunks:
        t0 = time.time()
        resp = transcribe_chunk(chunk.path, chunk.cache_path, phrases)
        logger.info(
            f"chunk {chunk.index} [{chunk.start:.0f}-{chunk.end:.0f}s]: "
            f"{time.time() - t0:.0f}s, "
            f"{len(resp.get('words') or [])} words"
        )
        responses.append(resp)

    # 4. merge into ElevenLabs-shaped payload
    payload = merge_chunks(chunks, responses)
    asr_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    meta = payload["_mai_meta"]
    logger.info(
        f"Merged {meta['chunks']} chunks: {meta['audio_seconds']:.0f}s audio, "
        f"${meta['cost_usd']:.4f} → {asr_path}"
    )
    timings["asr_seconds"] = time.perf_counter() - asr_t0

    # Keep the deterministic baseline unchanged; the no-hard-punctuation
    # policy applies only to the LLM candidate segmentation below.
    srt_path.write_text(convert_payload_to_srt(payload), encoding="utf-8")
    logger.success(f"SRT written: {srt_path}")
    if extract_frames:
        frames, manifest_path = prepare_reference_frames(
            input_path,
            work_dir / "reference_frames",
        )
        logger.info(
            f"Reference frames: {len(frames)} frames → {manifest_path}"
        )
        if ocr_json is None and os.getenv("MAIJEV_OCR_ENGINE") != "frames":
            from .ocr import recognize_frames

            ocr_json = recognize_frames(frames, work_dir / "ocr.json")
    ocr_items: list = []
    jev_results: list | None = None
    if ocr_json is not None:
        ocr_items = load_ocr_items(ocr_json)
        try:
            jev = JevClient.from_env()
        except RuntimeError:
            logger.info(
                "No Jev credentials (TYPESAFE_API_KEY or Cloudflare) — "
                "OCR items go to the pre-pass unfiltered"
            )
        else:
            jev_results = jev.classify(
                ocr_items,
                cache_dir=work_dir / "jev_cache",
            )
            ocr_context = render_context(ocr_items, jev_results)
            (work_dir / "ocr_classification.json").write_text(
                json.dumps(jev_results, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (work_dir / "ocr_context.txt").write_text(
                ocr_context,
                encoding="utf-8",
            )
            logger.info(
                f"Jev OCR context: {len(ocr_items)} observations, "
                f"{len(ocr_context.splitlines()) if ocr_context else 0} "
                "lines kept"
            )

    # 6. optional LLM stages: merge segmentation + zh translation
    if llm_segment or translate:
        from .prepass import run_prepass
        from .segment_llm import MergedLine, build_atoms, merge_utterances, trim_heads
        from .translate_llm import render_srt, translate_lines_with_heads

        # Deterministic word-level atoms; the LLM only merges them.
        split_t0 = time.perf_counter()
        atoms = build_atoms(payload)
        timings["split_seconds"] = time.perf_counter() - split_t0
        logger.info(f"{len(atoms)} atoms for LLM stage")

        if llm_segment:
            merge_t0 = time.perf_counter()
            lines = merge_utterances(atoms, work_dir / "merge_cache")
            timings["merge_seconds"] = time.perf_counter() - merge_t0
        else:
            lines = [
                MergedLine(a["start"], a["end"], a["text"], [i])
                for i, a in enumerate(atoms)
            ]

        ja_srt = work_dir / "out_llm_ja.srt"
        ja_srt.write_text(
            render_srt(lines, [l.text for l in lines]), encoding="utf-8"
        )
        logger.success(f"LLM-segmented JA SRT: {ja_srt}")
        result_path = ja_srt

        if translate:
            # Bilingual outputs are cleared up front and written only on
            # success, so a re-run never leaves a stale or uncorrected file.
            for name in ("out_ja_zh.srt", "ja_corrections.json"):
                (work_dir / name).unlink(missing_ok=True)
            # Shared text-only pre-pass: JEV-filtered OCR anchors + merged
            # lines -> glossary.md, injected into every translate batch.
            glossary_path = work_dir / "glossary.md"
            doubts: list[str] = []
            if ocr_json is not None or prepass or talents:
                # Cast names from source metadata are authoritative person
                # anchors — they bypass JEV and go straight to the pre-pass.
                cast_anchors = [
                    {"text": t, "kind": "person_name", "source": "cast"}
                    for t in talents
                ]
                prepass_t0 = time.perf_counter()
                text, doubts = run_prepass(
                    ocr_items,
                    jev_results,
                    lines,
                    extra_anchors=cast_anchors,
                    cache_dir=work_dir / "prepass_cache",
                )
                glossary_path.write_text(text + "\n", encoding="utf-8")
                timings["prepass_seconds"] = time.perf_counter() - prepass_t0
            if bilingual:
                lines, failed = _correct(
                    lines, wav_path, glossary_path, doubts, work_dir, timings
                )
                ja_srt.write_text(
                    render_srt(lines, [l.text for l in lines]), encoding="utf-8"
                )

            translate_t0 = time.perf_counter()
            zh, heads = translate_lines_with_heads(
                lines,
                work_dir / "zh_cache",
                glossary_path=(
                    glossary_path if glossary_path.exists() else None
                ),
            )
            timings["translate_seconds"] = time.perf_counter() - translate_t0
            # Chinese cues start after the interjections the model omitted.
            zh_lines = trim_heads(lines, heads, payload["words"])
            trimmed = sum(a.start != b.start for a, b in zip(lines, zh_lines))
            logger.info(f"{trimmed} cues start later after omitted heads; "
                        f"{zh.count(None)} filler-only lines dropped from zh")
            zh_srt = work_dir / "out_zh.srt"
            zh_srt.write_text(render_srt(zh_lines, zh), encoding="utf-8")
            logger.success(f"ZH SRT: {zh_srt}")
            if bilingual and not failed:
                bilingual_srt = work_dir / "out_ja_zh.srt"
                bilingual_srt.write_text(
                    render_srt(zh_lines, zh, bilingual=True), encoding="utf-8"
                )
                logger.success(f"JA/ZH bilingual SRT: {bilingual_srt}")
            result_path = zh_srt

    timings["wall_seconds"] = time.perf_counter() - run_t0
    (work_dir / "timings.json").write_text(
        json.dumps(timings, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info(f"Stage timings → {work_dir / 'timings.json'}: {timings}")
    if failed:
        raise RuntimeError(
            f"日文校正有 {len(failed)} 段失败（{', '.join(failed)}）：日文、中文字幕已输出，"
            "中日双语未输出；重新运行会从缓存继续"
        )
    return result_path


def _correct(lines, wav_path: Path, glossary_path: Path, doubts: list[str],
             work_dir: Path, timings: dict) -> tuple[list, list[str]]:
    """Gemini fixes misheard Japanese by ear; edits go to ja_corrections.json."""
    t0 = time.perf_counter()
    table = glossary.load(glossary_path if glossary_path.exists() else None)
    lines, edits, failed = correct_lines(
        lines, wav_path, table, doubts, work_dir / "correct_cache"
    )
    timings["correct_seconds"] = time.perf_counter() - t0
    (work_dir / "ja_corrections.json").write_text(
        json.dumps({"model": correct_model(), "failed": failed, "edits": edits},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for e in edits:
        mark = "" if e["applied"] else "（未采用：改动过大）"
        logger.info(f"correct {e['time']} {e['before']} → {e['after']}{mark}")
    return lines, failed


def main() -> None:
    parser = argparse.ArgumentParser(description="MAI-Transcribe-2 → SRT")
    parser.add_argument(
        "input",
        help="local media file, or a remote source: Bilibili BV… / TVer "
        "ep… / Abema 90-…_s…_p… / YouTube v=… or a full URL",
    )
    parser.add_argument("work_dir", type=Path, help="working/output directory")
    parser.add_argument("--srt", type=Path, default=None, help="SRT output path")
    parser.add_argument("--llm-segment", action="store_true",
                        help="LLM merge pass over utterances")
    parser.add_argument("--translate", action="store_true",
                        help="export JA and ZH SRT (implies segment)")
    parser.add_argument(
        "--bilingual",
        action="store_true",
        help="also export bilingual JA/ZH SRT; Gemini first corrects the "
        "Japanese against the audio (implies --translate; CORRECT_MODEL)",
    )
    parser.add_argument(
        "--extract-frames",
        action="store_true",
        help="extract sparse reference frames and OCR them (PADDLEOCR_TOKEN or the "
        "paddleocr package; skipped without either) for the Jev/pre-pass context",
    )
    parser.add_argument(
        "--ocr-json",
        type=Path,
        default=None,
        help="OCR observations JSON; Jev classifies, then a shared pre-pass "
        "produces glossary.md for translation",
    )
    parser.add_argument(
        "--prepass",
        action="store_true",
        help="run the shared glossary pre-pass on subtitle text alone "
        "(no OCR input; requires --translate)",
    )
    parser.add_argument(
        "--model",
        default=None,
        type=validate_model,
        choices=SUPPORTED_MODELS,
        help="model for all LLM stages (same as GEMINI_MODEL; "
        "per-stage overrides: SEGMENT_MODEL / TRANSLATE_MODEL / PREPASS_MODEL)",
    )
    for stage in ("segment", "translate"):
        parser.add_argument(
            f"--{stage}-model",
            default=None,
            type=validate_model,
            choices=SUPPORTED_MODELS,
            help=f"model for the {stage} stage only; overrides "
            f"{stage.upper()}_MODEL from .env",
        )
    parser.add_argument(
        "--max-gap",
        default=None,
        type=parse_gap,
        metavar="SECONDS",
        help="split merged lines at pauses this long or longer; overrides "
        "SEGMENT_MAX_GAP_S from .env (default 2.0)",
    )
    args = parser.parse_args()
    if args.max_gap is not None:
        os.environ["SEGMENT_MAX_GAP_S"] = str(args.max_gap)
    if args.model:
        os.environ["GEMINI_MODEL"] = args.model
    if args.segment_model:
        os.environ["SEGMENT_MODEL"] = args.segment_model
    if args.translate_model:
        os.environ["TRANSLATE_MODEL"] = args.translate_model
    run(
        args.input,
        args.work_dir,
        args.srt,
        llm_segment=args.llm_segment or args.translate or args.bilingual,
        translate=args.translate,
        bilingual=args.bilingual,
        ocr_json=args.ocr_json,
        extract_frames=args.extract_frames,
        prepass=args.prepass,
    )


if __name__ == "__main__":
    main()
