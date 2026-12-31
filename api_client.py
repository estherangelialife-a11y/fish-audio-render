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
    global _voices_cache
    now = time.monotonic()
    if _voices_cache and now - _voices_cache[0] < VOICES_CACHE_TTL:
        return list(_voices_cache[1])

    response = requests.get(f"{_base_url()}/api/voices", timeout=30)
    response.raise_for_status()
    entries = response.json().get("voices", [])
    names = {
        entry["name"]
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and len(entry["name"]) <= 120
        and not any(token in entry["name"].lower() for token in ("{", "error", "401", "unauthorized"))
        and (
            entry.get("provider") == "fish_audio_raine"
            or entry["name"].startswith("Fish Audio ")
        )
    }
    names.add(DEFAULT_VOICE)
    for extra in _env("FISH_AUDIO_EXTRA_VOICES").split(","):
        if extra.strip():
            names.add(extra.strip())

    voices = sorted(names, key=str.lower)
    _voices_cache = (now, voices)
    return list(voices)


def _proxy_request(text: str, timeout: float, voice: str) -> tuple[bytes, str]:
    """Observed flow: single POST, audio bytes in the response body, no polling."""
    base_url = _base_url()
    api_key = _env("FISH_AUDIO_API_KEY")

    headers: dict[str, str] = {
        "Accept": "*/*",
        "Content-Type": "application/json",
        "Origin": base_url,
        "Referer": f"{base_url}/",
        "User-Agent": "fish-audio-backend/1.0",
    }
    if api_key:
        # Captured admin/custom-voice header; optional for stock voices.
        headers["x-fish-audio-key"] = api_key

    payload: dict[str, Any] = {"voice": voice, "text": text, "chat": False}
    response = requests.post(
        f"{base_url}/api/synthesize",
        json=payload,
        headers=headers,
        timeout=timeout,
    )
    if not response.ok:
        raise RuntimeError(
            f"WebsimTalk synthesis failed ({response.status_code}): {response.text[:400]}"
        )
    return response.content, response.headers.get("Content-Type", "")


def _direct_request(text: str, api_key: str, reference_id: str, timeout: float) -> tuple[bytes, str]:
    """Direct Fish Audio TTS when the caller supplies their own key and voice reference ID."""
    model = _env("FISH_AUDIO_MODEL", default=DEFAULT_MODEL)
    payload: dict[str, Any] = {
        "text": text,
        "reference_id": reference_id,
        "format": "mp3",
        "latency": _env("FISH_AUDIO_LATENCY", default="normal"),
    }
    if model:
        payload["model"] = model

    response = requests.post(
        DIRECT_TTS_URL,
        json=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        timeout=timeout,
    )
    if not response.ok:
        raise RuntimeError(
            f"Fish Audio TTS failed ({response.status_code}): {response.text[:400]}"
        )
    return response.content, response.headers.get("Content-Type", "")


def generate_fish_audio(text: str, voice: str | None = None) -> str:
    """Synthesize Fish Audio speech for text, save MP3 to a temp path, return that path."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text must be a non-empty string")

    selected_voice = (voice or "").strip() if isinstance(voice, str) else _default_voice()
    if not selected_voice or len(selected_voice) > 120:
        raise ValueError("voice must be 1-120 characters")

    timeout = float(_env("FISH_AUDIO_TIMEOUT", default="120"))
    api_key = _env("FISH_AUDIO_API_KEY")
    reference_id = _env("FISH_AUDIO_REFERENCE_ID")

    if api_key and reference_id:
        content, content_type = _direct_request(text, api_key, reference_id, timeout)
    else:
        content, content_type = _proxy_request(text, timeout, selected_voice)

    mp3_bytes = _ensure_mp3(content, content_type)
    if not mp3_bytes:
        raise RuntimeError("Synthesis returned empty audio")

    output_path = _new_mp3_path()
    with open(output_path, "wb") as handle:
        handle.write(mp3_bytes)
    return output_path
