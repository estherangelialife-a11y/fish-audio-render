# language: Python 3.11+, file: api_client.py, target: Render (Linux, Python 3)
# Fish Audio TTS client. Default path reproduces the captured WebsimTalk POST /api/synthesize flow;
# optional direct path calls https://api.fish.audio/v1/tts when FISH_AUDIO_API_KEY + FISH_AUDIO_REFERENCE_ID are set.

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from typing import Any

import imageio_ffmpeg
import requests

# imageio-ffmpeg bundles a static ffmpeg binary; calling it directly avoids pydub's audioop dependency.
_FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()

OBSERVED_BASE_URL = "https://websimtalk.on.websim.com"
DIRECT_TTS_URL = "https://api.fish.audio/v1/tts"
DEFAULT_VOICE = "Fish Audio Matthew"  # captured from the "Fish Audio (Seediffusion)" voice pack
DEFAULT_MODEL = "speech-1.5"
VOICES_CACHE_TTL = 600
_voices_cache: tuple[float, list[str]] | None = None


def _env(*names: str, default: str = "") -> str:
    """Return the first non-empty environment variable among names."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return default


def _new_mp3_path() -> str:
    """Unique temp path so concurrent /audio requests never clobber each other."""
    fd, path = tempfile.mkstemp(prefix="fish_output_", suffix=".mp3")
    os.close(fd)
    return path


def _looks_like_mp3(data: bytes) -> bool:
    return data[:3] == b"ID3" or data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")


def _looks_like_wav(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _ensure_mp3(data: bytes, content_type: str) -> bytes:
    """WebsimTalk returns audio/wav; convert to real MP3 for audio/mpeg delivery."""
    if _looks_like_mp3(data):
        return data
    if not (_looks_like_wav(data) or "audio/" in content_type.lower()):
        raise RuntimeError(f"Unexpected non-audio response ({content_type}): {data[:300]!r}")

    try:
        proc = subprocess.run(
            [
                _FFMPEG_EXE,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                "pipe:0",
                "-vn",
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "192k",
                "-f",
                "mp3",
                "pipe:1",
            ],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Failed to run ffmpeg for MP3 conversion: {exc}") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(
            f"ffmpeg MP3 conversion failed ({proc.returncode}): {proc.stderr[:300].decode('utf-8', errors='replace')}"
        )
    return proc.stdout


def _base_url() -> str:
    return _env("WEBSIMTALK_BASE_URL", default=OBSERVED_BASE_URL).rstrip("/")


def _default_voice() -> str:
    return _env("FISH_AUDIO_VOICE", "WEBSIMTALK_VOICE", default=DEFAULT_VOICE)


def fetch_fish_voices() -> list[str]:
    """All Fish Audio voice names currently served by the observed /api/voices catalog."""
