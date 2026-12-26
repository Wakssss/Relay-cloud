"""Built-in local CPU transcription using faster-whisper + FFmpeg (no Voyager CLI required)."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def builtin_available():
    return importlib.util.find_spec("faster_whisper") is not None


def transcription_available(voyager_path=None):
    return bool(voyager_path or shutil.which("voyager") or builtin_available())


def transcription_command(video_path, output_folder, data_dir=None, voyager_path=None, prompt_hint=""):
    """Return a local transcription CLI command (Voyager if present, else built-in faster-whisper)."""
    voyager = voyager_path if voyager_path is not None else shutil.which("voyager")
    if voyager:
        return [voyager, "speech", "transcribe", str(video_path), "--local", "--output", str(output_folder)]
    if builtin_available():
        cmd = [sys.executable, str(Path(__file__).resolve()), "--local", str(video_path), str(output_folder)]
        if data_dir:
            cmd.append(str(data_dir))
        if prompt_hint:
            cmd.extend(["--prompt", str(prompt_hint)[:220]])
        return cmd
    return None


def _extract_16k_mono_wav(video_path, wav_path: Path):
    """Extract speech-conditioned 16kHz mono WAV to disk instead of buffering raw f32 PCM in RAM."""
    from media_tools import ensure_media_tools
    ensure_media_tools()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("Local transcription failed: FFmpeg is missing.")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    for af in ("highpass=f=75,lowpass=f=7800,dynaudnorm=f=200:g=11:p=0.92", None):
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000",
        ]
        if af:
            cmd += ["-af", af]
        cmd += ["-c:a", "pcm_s16le", str(wav_path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=360, creationflags=flags)
        if proc.returncode == 0 and wav_path.is_file() and wav_path.stat().st_size > 3200:
            return
    raise ValueError("Local transcription failed: could not decode audio from video (or audio is empty).")


def transcribe_to_folder(video_path, output_folder, data_dir=None, prompt_hint=""):
    os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    from faster_whisper import WhisperModel
    from transcript_quality import build_whisper_prompt, clean_and_repair_words, low_ram_environment

    base_data = Path(data_dir) if data_dir else (Path(__file__).resolve().parent / "data")
    models_dir = base_data / "speech-models"
    models_dir.mkdir(parents=True, exist_ok=True)
    is_low_ram = low_ram_environment()
    threads = 2 if is_low_ram else min(8, max(2, (os.cpu_count() or 4) * 2 // 3))
    default_model = "base" if is_low_ram else "distil-large-v3"
    model_name = (os.environ.get("RELAY_WHISPER_MODEL") or "").strip() or default_model

    effective_prompt = str(prompt_hint or "").strip() or build_whisper_prompt(filename=Path(str(video_path)).name)

    with tempfile.TemporaryDirectory(prefix="cutvelo_whisper_") as tmp:
        wav_path = Path(tmp) / "speech.wav"
        _extract_16k_mono_wav(video_path, wav_path)
        model = WhisperModel(
            model_name,
            device="cpu",
            compute_type="int8",
            download_root=str(models_dir),
            cpu_threads=threads,
        )
        transcribe_kwargs = dict(
            beam_size=2 if is_low_ram else 3,
            temperature=(0.0, 0.2, 0.4),
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 380, "speech_pad_ms": 200},
            condition_on_previous_text=False,
            compression_ratio_threshold=2.4,
            no_speech_threshold=0.6,
            repetition_penalty=1.1,
            no_repeat_ngram_size=4,
            initial_prompt=effective_prompt or None,
        )
        try:
            segments_iter, info = model.transcribe(
                str(wav_path),
                hallucination_silence_threshold=1.5,
                **transcribe_kwargs,
            )
        except TypeError:
            segments_iter, info = model.transcribe(str(wav_path), **transcribe_kwargs)

        raw_words = []
        raw_segments = []
        for seg in segments_iter:
            raw_segments.append({
                "start": float(seg.start),
                "end": float(seg.end),
                "text": (seg.text or "").strip(),
                "no_speech_prob": getattr(seg, "no_speech_prob", None),
                "avg_logprob": getattr(seg, "avg_logprob", None),
                "compression_ratio": getattr(seg, "compression_ratio", None),
            })
            if seg.words:
                for w in seg.words:
                    raw_words.append({
                        "text": (w.word or "").strip(),
                        "start": float(w.start),
                        "end": float(w.end),
                    })

    dur = getattr(info, "duration", None)
    words = clean_and_repair_words(raw_words, raw_segments=raw_segments, duration=dur)
    if not words:
        raise ValueError("Local transcription found no timed speech. Import an SRT or use another source.")
    out = Path(output_folder)
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcript.json").write_text(
        json.dumps({"words": words, "language": getattr(info, "language", "en"), "model": model_name}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    raw_argv = sys.argv[1:]
    prompt_arg = ""
    cleaned_args = []
    idx = 0
    while idx < len(raw_argv):
        a = raw_argv[idx]
        if a == "--local":
            idx += 1
            continue
        if a == "--prompt" and idx + 1 < len(raw_argv):
            prompt_arg = raw_argv[idx + 1]
            idx += 2
            continue
        cleaned_args.append(a)
        idx += 1
    if len(cleaned_args) < 2:
        raise SystemExit("Usage: local_transcription.py --local <video> <output_folder> [data_dir] [--prompt <hint>]")
    try:
        transcribe_to_folder(
            cleaned_args[0],
            cleaned_args[1],
            cleaned_args[2] if len(cleaned_args) > 2 else None,
            prompt_hint=prompt_arg,
        )
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
