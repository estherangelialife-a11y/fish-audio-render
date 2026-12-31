# language: Python 3.11+, file: server.py, target: Render (FastAPI + Uvicorn)
# CORS-enabled Fish Audio TTS backend for a Websim frontend.

from __future__ import annotations

import os
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from api_client import fetch_fish_voices, generate_fish_audio

app = FastAPI(title="Fish Audio TTS Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class AudioRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    voice: str | None = Field(default=None, max_length=120)


def _cleanup(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


@app.get("/health-check")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/voices")
def list_voices() -> dict[str, Any]:
    voices = fetch_fish_voices()
    return {"voices": voices, "count": len(voices)}


@app.post("/audio")
def create_audio(req: AudioRequest, background_tasks: BackgroundTasks) -> FileResponse:
    if not req.text.strip():
        raise HTTPException(status_code=400, detail="text must not be empty")
    audio_path = generate_fish_audio(req.text, req.voice)
    background_tasks.add_task(_cleanup, audio_path)
    return FileResponse(
        audio_path,
        media_type="audio/mpeg",
        filename="fish_audio.mp3",
    )
