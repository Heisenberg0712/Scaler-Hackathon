"""Free, self-hosted speech recognition with ai4bharat IndicConformer.

The model (ai4bharat/indic-conformer-600m-multilingual) runs locally, so no API key
is needed. It transcribes Indian languages only, and it needs the speaker's language
up front: it can neither transcribe English nor detect the spoken language.
Heavy ML dependencies are imported lazily so the API (and its tests) start without them.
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
# App language code -> IndicConformer language code. English is not supported by the model.
MODEL_LANGUAGES = {"hi-IN": "hi", "ta-IN": "ta"}
DECODERS = {"ctc", "rnnt"}

_model = None
_load_lock = threading.Lock()
# One inference at a time: the 600M model is CPU/GPU heavy and parallel runs only thrash.
_inference_lock = threading.Lock()


def supports(language: str | None) -> bool:
    return language in MODEL_LANGUAGES


def _load_model():
    global _model
    if _model is not None:
        return _model
    with _load_lock:
        if _model is not None:
            return _model
        settings = get_settings()
        try:
            from transformers import AutoModel
        except ImportError as exc:
            raise HTTPException(
                status_code=503,
                detail="Free speech recognition needs transformers, torch and onnxruntime. "
                       "Install backend/requirements.txt, or set STT_PROVIDER=sarvam.",
            ) from exc
        try:
            logger.info("Loading speech model %s (first load downloads it).", settings.indic_asr_model)
            _model = AutoModel.from_pretrained(
                settings.indic_asr_model, trust_remote_code=True, token=settings.hf_token or None,
            )
        except Exception as exc:  # network, gated-repo auth, corrupt cache, incompatible versions
            logger.exception("Could not load speech model %s", settings.indic_asr_model)
            raise HTTPException(
                status_code=503,
                detail="The free speech recognition model could not be loaded. Check the backend logs "
                       "(a Hugging Face login via HF_TOKEN may be required to download it).",
            ) from exc
        logger.info("Speech model %s is ready.", settings.indic_asr_model)
        return _model


def preload():
    """Load the model in the background so the first voice request is not slow."""
    def run():
        try:
            _load_model()
        except HTTPException:
            pass  # Already logged; requests will retry the load and report the error.
    threading.Thread(target=run, name="indic-asr-preload", daemon=True).start()


def _decode_audio(content: bytes, filename: str):
    """Decode any browser recording (webm/opus, mp4/aac, wav, ...) to 16 kHz mono float32."""
    import numpy as np
    import torch

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=503, detail="Free speech recognition needs ffmpeg installed on the backend server.")
    suffix = os.path.splitext(filename)[1][:10] or ".webm"
    # A real file (not a pipe) lets ffmpeg seek, which some mp4 recordings require.
    handle, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        result = subprocess.run(
            [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
             "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "pipe:1"],
            capture_output=True, timeout=60, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(status_code=504, detail="Reading the recording timed out. Please try a shorter message.") from exc
    finally:
        os.remove(path)
    if result.returncode != 0 or not result.stdout:
        logger.warning("ffmpeg could not decode audio: %s", result.stderr.decode("utf-8", "replace")[:500])
        raise HTTPException(status_code=422, detail="Could not read the recording. Please record again.")
    samples = np.frombuffer(result.stdout, dtype=np.float32).copy()
    if samples.size < SAMPLE_RATE // 10:
        raise HTTPException(status_code=422, detail="The recording is too short. Please speak a little longer.")
    return torch.from_numpy(samples).unsqueeze(0)


def _transcribe_sync(content: bytes, filename: str, language: str) -> str:
    settings = get_settings()
    decoder = settings.indic_asr_decoder.lower()
    if decoder not in DECODERS:
        raise HTTPException(status_code=500, detail="INDIC_ASR_DECODER must be ctc or rnnt.")
    model = _load_model()
    wav = _decode_audio(content, filename)
    import torch

    with _inference_lock, torch.inference_mode():
        output = model(wav, MODEL_LANGUAGES[language], decoder)
    if isinstance(output, (list, tuple)):
        output = output[0] if output else ""
    if not isinstance(output, str):
        raise HTTPException(status_code=502, detail="The speech model returned invalid transcription data.")
    return output


async def transcribe(content: bytes, filename: str, language: str):
    if language not in MODEL_LANGUAGES:
        raise HTTPException(status_code=422, detail="Free speech recognition supports Hindi and Tamil.")
    try:
        transcript = await asyncio.to_thread(_transcribe_sync, content, filename, language)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Speech model inference failed")
        raise HTTPException(status_code=502, detail="Speech recognition failed. Please try again.") from exc
    transcript = transcript.strip()
    if not transcript:
        raise HTTPException(status_code=422, detail="No speech was recognised. Please try speaking again.")
    # The language was chosen by the user, not detected, so no detection confidence is reported.
    return {"transcript": transcript, "language_code": language, "request_id": None,
            "language_probability": None}
