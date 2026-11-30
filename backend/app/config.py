from functools import lru_cache

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Speech-to-text provider:
    # - "auto" (default): uses Sarvam when SARVAM_API_KEY is set, otherwise local faster-whisper (zero API key).
    # - "whisper": always use local faster-whisper (supports Hindi, English, Tamil + auto-detect).
    # - "sarvam": always use Sarvam Saaras (requires SARVAM_API_KEY).
    # - "indic": self-hosted ai4bharat IndicConformer (Hindi/Tamil; requires HF_TOKEN for gated download).
    stt_provider: str = "auto"
    whisper_model: str = "base"
    whisper_preload: bool = False
    whisper_cache_dir: str = ""
    indic_asr_model: str = "ai4bharat/indic-conformer-600m-multilingual"
    indic_asr_decoder: str = "ctc"  # "ctc" is faster; "rnnt" can be slightly more accurate.
    indic_asr_preload: bool = False  # Load the model at startup instead of on the first voice request.
    hf_token: str = ""  # Hugging Face token; the model repo requires accepting its terms once.
    sarvam_api_key: str = Field(default="", validation_alias=AliasChoices("SARVAM_API_KEY", "SARVAM_KEY"))
    sarvam_stt_model: str = "saaras:v4"
    sarvam_stt_mode: str = "transcribe"
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_llm_model: str = "sarvam-105b"
    sarvam_translate_model: str = "sarvam-translate:v1"
    sarvam_api_base_url: str = "https://api.sarvam.ai"
    sarvam_tts_speakers: str = '{"hi-IN":"ritu_hi_conversation","en-IN":"roopa_en_conversational","ta-IN":"gokul_ta_narration"}'
    sarvam_keyterms: str = "Maggi,milk,bread,rice,sugar,atta,sunflower oil,biscuits,soap,shampoo,toothpaste"
    supabase_url: str = ""
    supabase_anon_key: str = ""
    supabase_service_role_key: str = ""
    database_url: str = "sqlite:///./kaamsaathi.db"
    jwt_secret_key: str = "replace-this-with-a-long-random-secret"
    app_env: str = "development"
    frontend_origin: str = "http://localhost:3000"
    public_shop_base_url: str = ""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()
