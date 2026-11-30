"""Zero-API-key, self-hosted speech recognition using faster-whisper (CTranslate2).

Unlike gated Hugging Face models, Whisper models are ungated, fast on CPU with int8
quantization, and natively support Hindi, English, Tamil, and automatic language
detection with confidence scores. Weights can be pre-baked into the Docker image.
"""
import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import threading

from fastapi import HTTPException

from app.config import get_settings

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
APP_TO_WHISPER = {"hi-IN": "hi", "en-IN": "en", "ta-IN": "ta"}
WHISPER_TO_APP = {"hi": "hi-IN", "en": "en-IN", "ta": "ta-IN"}

_model = None
_load_lock = threading.Lock()
_inference_lock = threading.Lock()


def _load_model():
    global _model
    if _model is not None:
        return _model
    with _load_lock:
        if _model is not None:
            return _model
        settings = get_settings()
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Local speech recognition needs faster-whisper. Install backend/requirements.txt or set SARVAM_API_KEY.",
            ) from exc
        try:
            logger.info("Loading local Whisper model '%s' (int8 on CPU).", settings.whisper_model)
            _model = WhisperModel(
                settings.whisper_model,
                device="cpu",
                compute_type="int8",
                download_root=settings.whisper_cache_dir or None,
            )
        except Exception as exc:
            logger.exception("Could not load Whisper model %s", settings.whisper_model)
            raise HTTPException(
                status_code=503,
                detail="Local speech recognition model could not be loaded. Check backend logs or set SARVAM_API_KEY.",
            ) from exc
        logger.info("Whisper model '%s' is ready.", settings.whisper_model)
        return _model


def preload():
    """Load the model in the background so the first voice turn is fast."""
    def run():
        try:
            _load_model()
        except HTTPException:
            pass
    threading.Thread(target=run, name="whisper-asr-preload", daemon=True).start()


def _decode_to_wav(content: bytes, filename: str) -> str:
    """Decode any browser recording (webm/opus, mp4/aac, wav, ...) to a 16 kHz mono WAV file."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="Local speech recognition needs ffmpeg installed on the backend.")
    suffix = os.path.splitext(filename)[1][:10] or ".webm"
    in_handle, in_path = tempfile.mkstemp(suffix=suffix)
    out_handle, out_path = tempfile.mkstemp(suffix=".wav")
    os.close(out_handle)
    try:
        with os.fdopen(in_handle, "wb") as f:
            f.write(content)
        result = subprocess.run(
            [ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
             "-i", in_path, "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "wav", out_path],
            capture_output=True, timeout=60, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        if os.path.exists(out_path):
            os.remove(out_path)
        raise HTTPException(status_code=504, detail="Reading the recording timed out. Please try a shorter message.") from exc
    finally:
        if os.path.exists(in_path):
            os.remove(in_path)
    if result.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 3200:
        if os.path.exists(out_path):
            os.remove(out_path)
        logger.warning("ffmpeg could not decode audio: %s", result.stderr.decode("utf-8", "replace")[:500])
        raise HTTPException(status_code=422, detail="Could not read the recording. Please record again.")
    return out_path


def _transcribe_sync(content: bytes, filename: str, language: str | None, keyterms: list[str] | None):
    model = _load_model()
    wav_path = _decode_to_wav(content, filename)
    whisper_lang = APP_TO_WHISPER.get(language) if language else None
    initial_prompt = None
    if keyterms:
        initial_prompt = "Kirana shop items and names: " + ", ".join(keyterms[:25])
    try:
        with _inference_lock:
            segments, info = model.transcribe(
                wav_path,
                language=whisper_lang,
                beam_size=1,
                vad_filter=True,
                initial_prompt=initial_prompt,
            )
            transcript = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
    finally:
        if os.path.exists(wav_path):
            os.remove(wav_path)
    detected_code = WHISPER_TO_APP.get(getattr(info, "language", "") or "", language or "en-IN")
    probability = getattr(info, "language_probability", None) if language is None else None
    if probability is not None:
        probability = round(float(probability), 4)
    return transcript, detected_code, probability


async def transcribe(content: bytes, filename: str, language: str | None = None,
                     keyterms: list[str] | None = None):
    try:
        transcript, detected_code, probability = await asyncio.to_thread(
            _transcribe_sync, content, filename, language, keyterms
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Whisper speech recognition failed")
        raise HTTPException(status_code=502, detail="Local speech recognition failed. Please try again.") from exc
    if not transcript:
        raise HTTPException(status_code=422, detail="No speech was recognised. Please try speaking again.")
    return {
        "transcript": transcript,
        "language_code": detected_code,
        "request_id": None,
        "language_probability": probability,
    }
