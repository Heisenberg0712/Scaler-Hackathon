import asyncio
import base64
import json
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers
from sqlalchemy import select

from app import models
from app import sarvam
from app.business import create_pending, customer_balance


def test_transcription_sends_multipart_audio_to_saaras(monkeypatch):
    seen = {}

    def handler(request):
        seen["request"] = request
        return httpx.Response(200, json={"transcript": "Ravi paid 300 rupees", "language_code": "en-IN", "language_probability": 0.94})

    settings = SimpleNamespace(
        stt_provider="sarvam",
        sarvam_api_key="test-key", sarvam_stt_model="saaras:v4", sarvam_stt_mode="transcribe",
        sarvam_keyterms="Maggi,Ravi", sarvam_api_base_url="https://api.sarvam.ai",
    )
    monkeypatch.setattr(sarvam, "get_settings", lambda: settings)
    monkeypatch.setattr(sarvam, "_client", lambda: httpx.AsyncClient(
        base_url=settings.sarvam_api_base_url,
        headers={"api-subscription-key": settings.sarvam_api_key},
        transport=httpx.MockTransport(handler),
    ))
    upload = UploadFile(
        filename="shop-audio.webm", file=BytesIO(b"wave-bytes"),
        headers=Headers({"content-type": "audio/webm;codecs=opus"}),
    )
    result = asyncio.run(sarvam.transcribe(upload, mode="codemix"))
    sent = seen["request"]
    body = sent.content.decode("latin-1")
    assert sent.url.path == "/speech-to-text"
    assert sent.headers["api-subscription-key"] == "test-key"
    assert "saaras:v4" in body and "codemix" in body
    assert 'name="language_code"\r\n\r\nunknown' in body
    assert 'name="keyterms"\r\n\r\n["Maggi", "Ravi"]' in body
    assert "wave-bytes" in body
    assert "Content-Type: audio/webm\r\n" in body
    assert "codecs=opus" not in body
    assert result == {"transcript": "Ravi paid 300 rupees", "language_code": "en-IN", "request_id": None, "language_probability": 0.94}


@pytest.mark.parametrize("language", [None, "en-IN"])
def test_transcription_hints_preserve_names_and_respect_provider_limits(monkeypatch, language):
    seen = []

    def handler(request):
        body = request.content.decode("utf-8")
        keyterms = body.split('name="keyterms"\r\n\r\n', 1)[1].split("\r\n", 1)[0]
        seen.extend(json.loads(keyterms))
        assert f'name="language_code"\r\n\r\n{language or "unknown"}' in body
        return httpx.Response(200, json={"transcript": "Anmol Tea", "language_code": "en-IN"})

    settings = SimpleNamespace(stt_provider="sarvam", sarvam_api_key="test-key", sarvam_stt_mode="transcribe",
                               sarvam_stt_model="saaras:v4", sarvam_keyterms="Maggi,Anmol Tea")
    monkeypatch.setattr(sarvam, "get_settings", lambda: settings)
    monkeypatch.setattr(sarvam, "_client", lambda: httpx.AsyncClient(
        base_url="https://api.sarvam.ai", transport=httpx.MockTransport(handler),
    ))
    result = asyncio.run(sarvam.transcribe(
        UploadFile(filename="voice.webm", file=BytesIO(b"audio")),
        language=language, keyterms=["Anmol Tea", "Anmol Tea", "x" * 65, ""] + [f"Product {i}" for i in range(60)],
    ))
    assert result["transcript"] == "Anmol Tea"
    assert len(seen) == 50 and seen[0] == "Anmol Tea"
    assert len(set(seen)) == 50 and all(0 < len(term) <= 64 for term in seen)


def _indic_settings(**overrides):
    return SimpleNamespace(**{
        "stt_provider": "indic", "sarvam_api_key": "", "sarvam_stt_mode": "transcribe",
        "sarvam_stt_model": "saaras:v4", "sarvam_keyterms": "", **overrides,
    })


@pytest.mark.parametrize("language", ["hi-IN", "ta-IN"])
def test_free_model_transcribes_indian_languages_without_an_api_key(monkeypatch, language):
    seen = {}

    async def fake_indic(content, filename, lang):
        seen.update(content=content, filename=filename, language=lang)
        return {"transcript": "रवि ने 300 रुपये दिए", "language_code": lang,
                "request_id": None, "language_probability": None}

    monkeypatch.setattr(sarvam, "get_settings", lambda: _indic_settings())
    monkeypatch.setattr(sarvam.indic_asr, "transcribe", fake_indic)
    monkeypatch.setattr(sarvam, "_client", lambda: pytest.fail("Sarvam must not be called"))
    result = asyncio.run(sarvam.transcribe(
        UploadFile(filename="voice.webm", file=BytesIO(b"audio")), language=language,
    ))
    assert seen == {"content": b"audio", "filename": "voice.webm", "language": language}
    assert result["language_code"] == language and result["transcript"]


@pytest.mark.parametrize("language, message", [
    ("en-IN", "English speech recognition needs SARVAM_API_KEY"),
    (None, "Automatic language detection needs SARVAM_API_KEY"),
])
def test_free_model_explains_unsupported_speech_without_an_api_key(monkeypatch, language, message):
    monkeypatch.setattr(sarvam, "get_settings", lambda: _indic_settings())
    with pytest.raises(sarvam.HTTPException) as error:
        asyncio.run(sarvam.transcribe(UploadFile(filename="voice.webm", file=BytesIO(b"audio")), language=language))
    assert error.value.status_code == 422
    assert message in error.value.detail


@pytest.mark.parametrize("language", ["en-IN", None])
def test_free_model_falls_back_to_sarvam_for_english_and_detection(monkeypatch, language):
    def handler(request):
        return httpx.Response(200, json={"transcript": "Ravi paid", "language_code": "en-IN", "language_probability": 0.9})

    async def fail_indic(*args):
        pytest.fail("The free model cannot handle this language")

    monkeypatch.setattr(sarvam, "get_settings", lambda: _indic_settings(sarvam_api_key="test-key"))
    monkeypatch.setattr(sarvam.indic_asr, "transcribe", fail_indic)
    monkeypatch.setattr(sarvam, "_client", lambda: httpx.AsyncClient(
        base_url="https://api.sarvam.ai", transport=httpx.MockTransport(handler),
    ))
    result = asyncio.run(sarvam.transcribe(UploadFile(filename="voice.webm", file=BytesIO(b"audio")), language=language))
    assert result["transcript"] == "Ravi paid"


def test_indic_model_result_is_normalised(monkeypatch):
    from app import indic_asr

    monkeypatch.setattr(indic_asr, "_transcribe_sync", lambda content, filename, language: "  नमस्ते  ")
    result = asyncio.run(indic_asr.transcribe(b"audio", "voice.webm", "hi-IN"))
    assert result == {"transcript": "नमस्ते", "language_code": "hi-IN", "request_id": None, "language_probability": None}

    monkeypatch.setattr(indic_asr, "_transcribe_sync", lambda content, filename, language: " ")
    with pytest.raises(sarvam.HTTPException) as error:
        asyncio.run(indic_asr.transcribe(b"audio", "voice.webm", "ta-IN"))
    assert error.value.status_code == 422


def test_tts_uses_configured_language_voice_and_model(monkeypatch):
    seen = {}
    audio = base64.b64encode(b"RIFF-test-audio").decode("ascii")

    def handler(request):
        seen["request"] = request
        return httpx.Response(200, json={"audios": [audio]})

    settings = SimpleNamespace(
        sarvam_api_key="test-key", sarvam_tts_model="bulbul:v4-flash",
        sarvam_tts_speakers='{"hi-IN":"ritu_hi_conversation","en-IN":"roopa_en_conversational","ta-IN":"gokul_ta_narration"}',
        sarvam_api_base_url="https://api.sarvam.ai",
    )
    monkeypatch.setattr(sarvam, "get_settings", lambda: settings)
    monkeypatch.setattr(sarvam, "_client", lambda: httpx.AsyncClient(
        base_url=settings.sarvam_api_base_url,
        headers={"api-subscription-key": settings.sarvam_api_key},
        transport=httpx.MockTransport(handler),
    ))
    result = asyncio.run(sarvam.speak("Namaste", "en-IN"))
    body = json.loads(seen["request"].content)
    assert seen["request"].url.path == "/text-to-speech"
    assert seen["request"].headers["api-subscription-key"] == "test-key"
    assert body["model"] == "bulbul:v4-flash"
    assert body["target_language_code"] == "en-IN"
    assert body["speaker"] == "roopa_en_conversational"
    assert result == b"RIFF-test-audio"


def test_assistant_calls_scoped_business_tool_then_returns_provider_response(monkeypatch, db):
    shop = db.info["shop"]
    product = db.info["product"]
    calls = []

    def handler(request):
        payload = json.loads(request.content)
        calls.append(payload)
        if len(calls) == 1:
            return httpx.Response(200, json={"choices": [{"message": {
                "role": "assistant", "content": None, "tool_calls": [{
                    "id": "call-search-1", "type": "function",
                    "function": {"name": "search_products", "arguments": '{"query":"Maggi"}'},
                }],
            }}]})
        tool_messages = [message for message in payload["messages"] if message.get("role") == "tool"]
        assert len(tool_messages) == 1
        assert product.id in tool_messages[0]["content"]
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant", "content": "Maggi has 20 packs in stock.",
        }}]})

    settings = SimpleNamespace(
        sarvam_api_key="test-key", sarvam_llm_model="sarvam-105b",
        sarvam_api_base_url="https://api.sarvam.ai",
    )
    monkeypatch.setattr(sarvam, "get_settings", lambda: settings)
    monkeypatch.setattr(sarvam, "_llm_client", lambda: httpx.AsyncClient(
        base_url=settings.sarvam_api_base_url,
        headers={"api-subscription-key": settings.sarvam_api_key},
        transport=httpx.MockTransport(handler),
    ))
    result = asyncio.run(sarvam.assistant_reply(db, shop, "How much Maggi is left?", "en-IN", None))
    assert result["text"] == "Maggi has 20 packs in stock."
    assert result["pending_action"] is None
    assert result["destination"] == "Inventory"
    assert calls[0]["tools"]
    assert calls[0]["tools"][0]["function"]["name"] == "search_products"
    assert db.scalar(select(models.Conversation).where(models.Conversation.id == result["conversation_id"]))


def test_voice_followup_can_correct_then_confirm_a_pending_payment(monkeypatch, db):
    shop = db.info["shop"]
    customer = db.info["customer"]
    db.add(models.CustomerLedger(
        shop_id=shop.id, customer_id=customer.id, amount=Decimal("100"),
        entry_type="charge",
    ))
    db.commit()
    action = create_pending(db, shop.id, "record_customer_payment", {
        "customer_id": customer.id, "amount": "30",
    }, summary="Record ₹30.00 payment from Ravi.")
    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(sarvam_api_key="test-key"))

    corrected = asyncio.run(sarvam.assistant_reply(
        db, shop, "Actually, make it 50", "en-IN", None,
    ))
    assert corrected["pending_action"]["action_id"] == action.id
    assert corrected["pending_action"]["summary"] == "Record ₹50.00 payment from Ravi."
    assert customer_balance(db, shop.id, customer.id) == Decimal("100.00")

    confirmed = asyncio.run(sarvam.assistant_reply(
        db, shop, "Yes", "en-IN", corrected["conversation_id"],
    ))
    assert confirmed["pending_action"] is None
    assert confirmed["text"] == "Payment recorded. The new balance is ₹50.00."
    assert customer_balance(db, shop.id, customer.id) == Decimal("50.00")


def test_negative_voice_followup_cancels_without_ledger_write(monkeypatch, db):
    shop = db.info["shop"]
    customer = db.info["customer"]
    db.add(models.CustomerLedger(
        shop_id=shop.id, customer_id=customer.id, amount=Decimal("75"),
        entry_type="charge",
    ))
    db.commit()
    action = create_pending(db, shop.id, "record_customer_payment", {
        "customer_id": customer.id, "amount": "25",
    }, summary="Record ₹25.00 payment from Ravi.")
    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(sarvam_api_key="test-key"))

    cancelled = asyncio.run(sarvam.assistant_reply(db, shop, "No", "en-IN", None))
    db.refresh(action)
    assert action.status == "cancelled"
    assert cancelled["pending_action"] is None
    assert cancelled["text"] == "Cancelled. Nothing was changed."
    assert customer_balance(db, shop.id, customer.id) == Decimal("75.00")


def test_auto_stt_switches_between_whisper_and_sarvam(monkeypatch):
    seen = {}

    async def fake_whisper(content, filename, language=None, keyterms=None):
        seen.update(content=content, language=language)
        return {"transcript": "aaj ki kamai", "language_code": "hi-IN",
                "request_id": None, "language_probability": 0.91}

    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(
        stt_provider="auto", sarvam_api_key="", sarvam_stt_mode="transcribe",
        sarvam_stt_model="saaras:v4", sarvam_keyterms="", whisper_model="base",
        indic_asr_model="ai4bharat/indic-conformer-600m-multilingual",
        sarvam_llm_model="sarvam-105b", sarvam_translate_model="sarvam-translate:v1",
    ))
    monkeypatch.setattr(sarvam.whisper_asr, "transcribe", fake_whisper)
    result = asyncio.run(sarvam.transcribe(UploadFile(filename="voice.webm", file=BytesIO(b"audio"))))
    assert result["transcript"] == "aaj ki kamai"
    assert seen["content"] == b"audio"
    status = sarvam.voice_provider_status()
    assert status["mode"] == "local" and status["stt"] == "whisper"


def test_zero_key_local_assistant_handles_sale_confirmation_and_translator(monkeypatch, db):
    shop = db.info["shop"]
    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(sarvam_api_key=""))

    briefing = asyncio.run(sarvam.assistant_reply(db, shop, "Aaj ki kamai kitni hui?", "hi-IN", None))
    assert briefing["destination"] == "Reports"
    assert briefing["pending_action"] is None

    staged = asyncio.run(sarvam.assistant_reply(db, shop, "2 Maggi cash mein becha", "hi-IN", briefing["conversation_id"]))
    assert staged["pending_action"] is not None
    assert staged["confirmation_prompt"] is True

    confirmed = asyncio.run(sarvam.assistant_reply(db, shop, "Haan save kar do", "hi-IN", briefing["conversation_id"]))
    assert confirmed["pending_action"] is None
    assert "दर्ज" in confirmed["text"]

    translate = asyncio.run(sarvam.assistant_reply(db, shop, "Customer se baat karni hai", "hi-IN", briefing["conversation_id"]))
    assert translate["destination"] == "Translator"
    assert translate["intent"] == "translate"

    add_cust = asyncio.run(sarvam.assistant_reply(db, shop, "Add new customer Ramesh 9876543210", "en-IN", briefing["conversation_id"]))
    assert add_cust["pending_action"] is not None
    assert "Ramesh" in add_cust["pending_action"]["summary"]
    assert add_cust["destination"] == "Customers"

    cust_confirmed = asyncio.run(sarvam.assistant_reply(db, shop, "Yes", "en-IN", briefing["conversation_id"]))
    assert cust_confirmed["pending_action"] is None
    assert "Ramesh" in cust_confirmed["text"]
    assert db.scalar(select(models.Customer).where(models.Customer.shop_id == shop.id, models.Customer.name == "Ramesh")) is not None


def test_sarvam_key_env_alias_is_supported(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("SARVAM_KEY", "alias-secret-key")
    loaded = Settings(_env_file=None)
    assert loaded.sarvam_api_key == "alias-secret-key"


def test_record_purchase_can_create_new_supplier_and_add_stock_on_confirm(monkeypatch, db):
    shop = db.info["shop"]
    product = db.info["product"]
    starting_stock = product.stock
    staged = sarvam.execute_tool(db, shop, "record_purchase", {
        "supplier_name": "Ram Suppliers",
        "items": [{"product_id": product.id, "quantity": 2, "unit_price": 40}],
        "payment_method": "cash",
    })
    assert staged["confirmation_required"] is True
    assert "Ram Suppliers (new supplier)" in staged["summary"]
    # Supplier and stock must NOT change until confirmed.
    assert db.scalar(select(models.Supplier).where(models.Supplier.shop_id == shop.id, models.Supplier.name == "Ram Suppliers")) is None

    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(sarvam_api_key=""))
    confirmed = asyncio.run(sarvam.assistant_reply(db, shop, "हाँ", "hi-IN", None))
    assert confirmed["pending_action"] is None
    assert "खरीद दर्ज" in confirmed["text"]
    db.refresh(product)
    assert product.stock == starting_stock + Decimal("2")
    assert db.scalar(select(models.Supplier).where(models.Supplier.shop_id == shop.id, models.Supplier.name == "Ram Suppliers")) is not None


def test_cross_script_names_deduplicate_and_search(db):
    shop = db.info["shop"]
    vikas = models.Customer(shop_id=shop.id, name="Vikas")
    db.add(vikas)
    db.commit()

    # Searching in Hindi Devanagari must find the English-named customer.
    found = sarvam.execute_tool(db, shop, "search_customer", {"query": "विकास"})
    assert len(found) == 1 and found[0]["name"] == "Vikas"

    # Creating "विकास" must be blocked as a duplicate of "Vikas".
    with pytest.raises(ValueError, match="already exists"):
        sarvam.execute_tool(db, shop, "create_customer", {"name": "विकास"})

    # Same cross-script protection for suppliers ("Ram Suppliers" vs "राम सप्लायर्स").
    from app.names import names_match
    assert names_match("Ram Suppliers", "राम सप्लायर्स")
    assert names_match("Ramesh", "रमेश")


def test_autonomous_mode_executes_immediately_and_voice_undo_reverses_stock(monkeypatch, db):
    shop = db.info["shop"]
    product = db.info["product"]
    starting_stock = product.stock
    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(sarvam_api_key=""))

    # Autonomous mode executes sale immediately without waiting for "Yes".
    auto_sale = asyncio.run(sarvam.assistant_reply(
        db, shop, "2 Maggi cash mein becha", "hi-IN", None, autonomous=True,
    ))
    assert auto_sale["pending_action"] is None
    assert auto_sale["executed_action"] is not None
    db.refresh(product)
    assert product.stock == starting_stock - Decimal("2")

    # Voice undo reverses the sale and restores exact stock.
    undone = asyncio.run(sarvam.assistant_reply(
        db, shop, "Undo", "en-IN", auto_sale["conversation_id"], autonomous=True,
    ))
    assert undone["intent"] == "undo"
    assert undone["undone_action"]["undone"] is True
    db.refresh(product)
    assert product.stock == starting_stock

    # New read tools: list_suppliers and get_purchases_history
    suppliers_res = sarvam.execute_tool(db, shop, "list_suppliers", {})
    assert suppliers_res["total"] >= 1
    purchases_res = sarvam.execute_tool(db, shop, "get_purchases_history", {})
    assert "purchases" in purchases_res

    # record_customer_udhaar with brand-new customer_name creates customer + udhaar atomically.
    staged = sarvam.execute_tool(db, shop, "record_customer_udhaar", {"customer_name": "Pankaj", "amount": 350})
    assert "Pankaj (new customer)" in staged["summary"]
    confirmed = asyncio.run(sarvam.assistant_reply(db, shop, "हाँ", "hi-IN", None))
    assert confirmed["pending_action"] is None
    pankaj = db.scalar(select(models.Customer).where(models.Customer.shop_id == shop.id, models.Customer.name == "Pankaj"))
    assert pankaj is not None
    assert customer_balance(db, shop.id, pankaj.id) == Decimal("350.00")


def test_provider_switch_keeps_model_stack_strictly_paired(monkeypatch):
    monkeypatch.setattr(sarvam, "get_settings", lambda: SimpleNamespace(
        stt_provider="auto", sarvam_api_key="test-key", sarvam_stt_model="saaras:v4",
        sarvam_tts_model="bulbul:v4-flash", sarvam_llm_model="sarvam-105b",
        sarvam_translate_model="sarvam-translate:v1", whisper_model="base",
        indic_asr_model="ai4bharat/indic-conformer-600m-multilingual",
    ))
    try:
        local_status = sarvam.set_provider_mode("local")
        assert local_status["mode"] == "local"
        assert local_status["stt"] == "whisper"
        assert local_status["tts"] == "edge-tts"
        assert local_status["llm"] == "local-kirana-nlu"
        assert local_status["translation"] == "local-translator"

        sarvam_status = sarvam.set_provider_mode("sarvam")
        assert sarvam_status["mode"] == "sarvam"
        assert sarvam_status["stt"] == "sarvam"
        assert sarvam_status["tts"] == "bulbul:v4-flash"
        assert sarvam_status["llm"] == "sarvam-105b"
        assert sarvam_status["translation"] == "sarvam-translate:v1"
    finally:
        sarvam.set_provider_mode("auto")





