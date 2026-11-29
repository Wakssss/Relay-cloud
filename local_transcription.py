"""Built-in local CPU transcription using faster-whisper + FFmpeg (no Voyager CLI required)."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def builtin_available():
    return importlib.util.find_spec("faster_whisper") is not None


def transcription_available(voyager_path=None):
    return bool(voyager_path or shutil.which("voyager") or builtin_available())


def transcription_command(video_path, output_folder, data_dir=None, voyager_path=None):
    """Return a local transcription CLI command (Voyager if present, else built-in faster-whisper)."""
    voyager = voyager_path if voyager_path is not None else shutil.which("voyager")
    if voyager:
        return [voyager, "speech", "transcribe", str(video_path), "--local", "--output", str(output_folder)]
    if builtin_available():
        cmd = [sys.executable, str(Path(__file__).resolve()), "--local", str(video_path), str(output_folder)]
        if data_dir:
            cmd.append(str(data_dir))
        return cmd
    return None


def _decode_16k_mono(video_path):
    from media_tools import ensure_media_tools
    ensure_media_tools()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("Local transcription failed: FFmpeg is missing.")
    proc = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-",
        ],
        capture_output=True,
        timeout=300,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError("Local transcription failed: could not decode audio from video.")
    import numpy as np
    return np.frombuffer(proc.stdout, dtype=np.float32)


def transcribe_to_folder(video_path, output_folder, data_dir=None):
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    audio = _decode_16k_mono(video_path)
    if len(audio) < 1600:
        raise ValueError("Local transcription failed: video audio is empty or too short.")
    from faster_whisper import WhisperModel
    base_data = Path(data_dir) if data_dir else (Path(__file__).resolve().parent / "data")
    models_dir = base_data / "speech-models"
    models_dir.mkdir(parents=True, exist_ok=True)
    threads = min(8, max(2, (os.cpu_count() or 4) * 2 // 3))
    model_name = os.environ.get("RELAY_WHISPER_MODEL", "distil-large-v3")
    model = WhisperModel(
        model_name,
        device="cpu",
        compute_type="int8",
        download_root=str(models_dir),
        cpu_threads=threads,
    )
    segments, info = model.transcribe(
        audio,
        beam_size=3,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 400},
        condition_on_previous_text=True,
    )
    words = []
    for seg in segments:
        if seg.words:
            for w in seg.words:
                text = (w.word or "").strip()
                if text and w.end > w.start:
                    words.append({"text": text, "start": round(float(w.start), 3), "end": round(float(w.end), 3)})
        else:
            text = (seg.text or "").strip()
            if text and seg.end > seg.start:
                words.append({"text": text, "start": round(float(seg.start), 3), "end": round(float(seg.end), 3)})
    if not words:
        raise ValueError("Local transcription found no timed speech. Import an SRT or use another source.")
    out = Path(output_folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcript.json").write_text(
        json.dumps({"words": words, "language": getattr(info, "language", "en")}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--local"]
    if len(args) < 2:
        raise SystemExit("Usage: local_transcription.py --local <video> <output_folder> [data_dir]")
    try:
        transcribe_to_folder(args[0], args[1], args[2] if len(args) > 2 else None)
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
