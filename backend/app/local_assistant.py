"""Zero-API-key fallbacks for TTS, language ID, translation, and Kirana business NLU.

Used automatically when SARVAM_API_KEY is not configured so `docker compose up`
works out of the box with zero external API keys. All business reads and staged
writes execute through the exact same database models and pending-action flow.
"""
import asyncio
import logging
import re
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.business import calculate_summary, customer_balance, date_window, supplier_balance

logger = logging.getLogger(__name__)

EDGE_TTS_VOICES = {
    "hi-IN": "hi-IN-SwaraNeural",
    "en-IN": "en-IN-NeerjaNeural",
    "ta-IN": "ta-IN-PallaviNeural",
}

TRANSLATE_LANG = {"hi-IN": "hi", "en-IN": "en", "ta-IN": "ta"}

HINDI_NUMBERS = {
    "ek": 1, "एक": 1, "one": 1, "ஒன்று": 1, "oru": 1,
    "do": 2, "दो": 2, "two": 2, "இரண்டு": 2, "rendu": 2,
    "teen": 3, "तीन": 3, "three": 3, "மூன்று": 3, "moonu": 3,
    "chaar": 4, "char": 4, "चार": 4, "four": 4, "நான்கு": 4,
    "paanch": 5, "panch": 5, "पांच": 5, "पाँच": 5, "five": 5, "ஐந்து": 5,
    "chhah": 6, "che": 6, "छह": 6, "six": 6,
    "saat": 7, "सात": 7, "seven": 7,
    "aath": 8, "आठ": 8, "eight": 8,
    "nau": 9, "नौ": 9, "nine": 9,
    "das": 10, "दस": 10, "ten": 10,
}

# Product aliases so Hindi/Tamil/Hinglish speech matches seeded English product names too.
PRODUCT_ALIASES = {
    "maggi": ["maggi", "maggie", "मैगी", "மேகி"],
    "milk": ["milk", "doodh", "dudh", "दूध", "பால்", "paal"],
    "bread": ["bread", "ब्रेड", "பிரெட்"],
    "rice": ["rice", "chawal", "चावल", "அரிசி", "arisi"],
    "sugar": ["sugar", "cheeni", "chini", "चीनी", "சர்க்கரை", "sarkkarai"],
    "atta": ["atta", "aata", "flour", "आटा", "கோதுமை"],
    "sunflower oil": ["oil", "tel", "sunflower", "तेल", "எண்ணெய்", "ennai"],
    "parle-g biscuits": ["biscuit", "biscuits", "parle", "बिस्कुट", "பிஸ்கட்"],
    "bath soap": ["soap", "sabun", "साबुन", "சோப்பு"],
    "shampoo": ["shampoo", "शैम्पू", "ஷாம்பூ"],
    "toothpaste": ["toothpaste", "paste", "टूथपेस्ट", "பற்பசை"],
}


async def speak_local(text: str, language: str) -> bytes:
    """Synthesise natural Indian speech with edge-tts (zero API key)."""
    try:
        import edge_tts
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="Local voice playback needs edge-tts installed or SARVAM_API_KEY configured.",
        ) from exc
    voice = EDGE_TTS_VOICES.get(language, EDGE_TTS_VOICES["en-IN"])
    try:
        communicator = edge_tts.Communicate(text, voice)
        chunks: list[bytes] = []
        async for chunk in communicator.stream():
            if chunk.get("type") == "audio":
                chunks.append(chunk["data"])
        audio = b"".join(chunks)
    except Exception as exc:
        logger.warning("edge-tts playback failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="Voice audio generation is temporarily unavailable offline. Browser speech fallback can be used.",
        ) from exc
    if not audio:
        raise HTTPException(status_code=502, detail="Voice synthesis returned no audio.")
    return audio


def identify_language_local(text: str) -> str:
    """Script-based + Hinglish heuristic language identification for hi-IN / ta-IN / en-IN."""
    devanagari = sum(1 for ch in text if "\u0900" <= ch <= "\u097F")
    tamil = sum(1 for ch in text if "\u0B80" <= ch <= "\u0BFF")
    if tamil >= 2 and tamil >= devanagari:
        return "ta-IN"
    if devanagari >= 2:
        return "hi-IN"
    lowered = f" {text.lower()} "
    hindi_markers = (
        " kitna ", " kitni ", " aaj ", " kamai ", " becha ", " diya ", " diye ",
        " udhaar ", " udhar ", " baaki ", " rupaye ", " rupay ", " grahak ",
        " kharch ", " kharcha ", " haan ", " nahi ", " chahiye ", " namaste ",
    )
    if any(marker in lowered for marker in hindi_markers):
        return "hi-IN"
    tamil_markers = (" vanakkam ", " evvalavu ", " vendum ", " paal ", " arisi ", " nanri ")
    if any(marker in lowered for marker in tamil_markers):
        return "ta-IN"
    return "en-IN"


def _translate_sync(text: str, source_language: str, target_language: str) -> str:
    from deep_translator import GoogleTranslator
    src = TRANSLATE_LANG[source_language]
    tgt = TRANSLATE_LANG[target_language]
    return GoogleTranslator(source=src, target=tgt).translate(text) or text


async def translate_local(text: str, source_language: str, target_language: str) -> str:
    """Zero-API-key translation using deep-translator with graceful original-text fallback."""
    try:
        translated = await asyncio.to_thread(_translate_sync, text, source_language, target_language)
        if translated and translated.strip():
            return translated.strip()
    except Exception as exc:
        logger.warning("Local translation fallback failed: %s", exc)
    return text


def _extract_number(text: str) -> Decimal | None:
    match = re.search(r"(?:₹|rs\.?\s*)?(\d+(?:\.\d{1,2})?)", text, re.IGNORECASE)
    if match:
        return Decimal(match.group(1))
    for token in re.findall(r"[^\s,।.?!]+", text.lower()):
        if token in HINDI_NUMBERS:
            return Decimal(HINDI_NUMBERS[token])
    return None


def _match_product(db: Session, shop_id: str, text: str) -> models.Product | None:
    lowered = text.lower()
    products = db.scalars(select(models.Product).where(
        models.Product.shop_id == shop_id, models.Product.is_archived.is_(False),
    )).all()
    for product in products:
        if product.name.lower() in lowered:
            return product
    for product in products:
        aliases = PRODUCT_ALIASES.get(product.name.lower(), [])
        if any(alias in lowered for alias in aliases):
            return product
    for product in products:
        first_word = product.name.lower().split()[0]
        if len(first_word) >= 3 and first_word in lowered:
            return product
    return None


def _match_customer(db: Session, shop_id: str, text: str) -> models.Customer | None:
    lowered = text.lower()
    customers = db.scalars(select(models.Customer).where(models.Customer.shop_id == shop_id)).all()
    for customer in customers:
        if customer.name.lower() in lowered:
            return customer
    # Handle Hindi/Tamil phonetic spellings of seeded demo customers.
    if any(w in lowered for w in ("रवि", "ரவி")):
        return next((c for c in customers if c.name.lower() == "ravi"), None)
    if any(w in lowered for w in ("सीता", "சீதா")):
        return next((c for c in customers if c.name.lower() == "sita"), None)
    return None


def _payment_method(text: str) -> str:
    lowered = text.lower()
    if any(w in lowered for w in ("upi", "यूपीआई", "gpay", "phonepe", "paytm", "online")):
        return "upi"
    if any(w in lowered for w in ("credit", "udhaar", "udhar", "उधार", "கடன்", "baaki", "बाकी")):
        return "credit"
    return "cash"


def _fmt_money(amount) -> str:
    val = Decimal(str(amount))
    return f"₹{int(val)}" if val == int(val) else f"₹{val:.2f}"


def _localized(language: str, en: str, hi: str, ta: str) -> str:
    return {"en-IN": en, "hi-IN": hi, "ta-IN": ta}.get(language, en)


def local_assistant_turn(
    db: Session,
    shop: models.Shop,
    message: str,
    language: str,
    conversation: models.Conversation,
    active_action: models.PendingAction | None,
    execute_tool_fn,
    tool_destinations: dict[str, str],
) -> dict:
    """Deterministic multilingual Kirana NLU router for zero-API-key operation."""
    text = message.strip()
    lowered = text.lower()

    def finish(reply: str, *, pending=None, tool_results=None, destination=None,
               intent="local_assistant", confirmation_prompt=False):
        db.add(models.ConversationMessage(conversation_id=conversation.id, role="assistant", content=reply))
        db.commit()
        return {
            "text": reply,
            "language": language,
            "conversation_id": conversation.id,
            "pending_action": pending,
            "tool_results": tool_results or [],
            "destination": destination,
            "intent": intent,
            "ui_action": None,
            "clarification_required": False,
            "confirmation_prompt": confirmation_prompt,
        }

    existing_pending = (
        {"confirmation_required": True, "action_id": active_action.id, "summary": active_action.summary}
        if active_action else None
    )

    # 1. Translator / Customer conversation switch
    if any(k in lowered for k in (
        "translator", "translate", "customer se baat", "ग्राहक से बात", "अनुवाद",
        "மொழிபெயர்", "வாடிக்கையாளர்", "bilingual", "language mode",
    )):
        result = execute_tool_fn(db, shop, "navigate_app", {"page": "Translator"})
        reply = _localized(
            language,
            "Opening Bilingual Counter Translator. Ask the customer to speak first.",
            "ग्राहक अनुवादक खोल रहा हूँ। पहले ग्राहक को बोलने के लिए कहें।",
            "வாடிக்கையாளர் மொழிபெயர்ப்பாளரைத் திறக்கிறேன். முதலில் வாடிக்கையாளரைப் பேசச் சொல்லுங்கள்.",
        )
        return finish(reply, pending=existing_pending, tool_results=[{"tool": "navigate_app", "result": result}],
                      destination="Translator", intent="translate")

    # 1b. Add a new customer (e.g. "Add customer Ramesh 9876543210" / "नया ग्राहक रमेश जोड़ो")
    is_add_customer = (
        any(k in lowered for k in ("customer", "grahak", "ग्राहक", "வாடிக்கையாளர்"))
        and any(k in lowered for k in ("add", "new", "create", "naya", "नया", "जोड़", "जोड़ो", "जोड", "சேர்", "புதிய"))
    )
    if is_add_customer:
        if existing_pending:
            reply = _localized(
                language,
                "A previous change is still waiting for confirmation. Say yes to save or no to cancel it first.",
                "पिछला बदलाव अभी पुष्टि का इंतज़ार कर रहा है। पहले हाँ कहकर सेव करें या नहीं कहकर रद्द करें।",
                "முந்தைய மாற்றம் உறுதிப்பாட்டிற்காக காத்திருக்கிறது. முதலில் ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
            )
            return finish(reply, pending=existing_pending, confirmation_prompt=True)
        phone_match = re.search(r"\b(\d{10})\b", text)
        phone = phone_match.group(1) if phone_match else None
        cleaned_name = re.sub(r"\b\d{10}\b", "", text)
        cleaned_name = re.sub(
            r"(?i)\b(please|add|new|create|customer|named|name|is|with|phone|number|no|ka|ko|naya|grahak|jodo|jod|do|kar|karo)\b",
            " ",
            cleaned_name,
        )
        for marker in ("नया", "ग्राहक", "जोड़ो", "जोड़", "जोड", "करो", "दो", "का", "नाम", "फोन", "नंबर", "புதிய", "வாடிக்கையாளர்", "சேர்க்கவும்", "சேர்"):
            cleaned_name = cleaned_name.replace(marker, " ")
        cleaned_name = " ".join(cleaned_name.strip(".,!?;:।॥…- ").split())
        if len(cleaned_name) < 2:
            reply = _localized(
                language,
                "What is the new customer's name?",
                "नए ग्राहक का नाम क्या है?",
                "புதிய வாடிக்கையாளரின் பெயர் என்ன?",
            )
            return finish(reply, pending=existing_pending, destination="Customers", intent="clarification")
        args = {"name": cleaned_name}
        if phone:
            args["phone"] = phone
        try:
            result = execute_tool_fn(db, shop, "create_customer", args)
        except ValueError as exc:
            return finish(str(exc), pending=existing_pending, destination="Customers")
        phone_note = f" ({phone})" if phone else ""
        reply = _localized(
            language,
            f"Prepared: add customer {cleaned_name}{phone_note}. Say yes to save or no to cancel.",
            f"तैयार है: नया ग्राहक {cleaned_name}{phone_note} जोड़ें। सेव करने के लिए हाँ कहें या नहीं।",
            f"தயார்: புதிய வாடிக்கையாளர் {cleaned_name}{phone_note} சேர்க்கவா? சேமிக்க ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
        )
        return finish(reply, pending=result, tool_results=[{"tool": "create_customer", "result": result}],
                      destination="Customers", intent="create_customer", confirmation_prompt=True)

    # 2. Record customer udhaar charge OR payment
    customer = _match_customer(db, shop.id, text)
    amount = _extract_number(text)
    is_udhaar_given = (
        any(k in lowered for k in ("udhaar", "udhar", "credit", "उधार", "கடன்"))
        and any(k in lowered for k in ("ko ", "gave", "give", "diya", "दिया", "को "))
        and not any(k in lowered for k in ("ne ", "paid", "collect", "received", "ने "))
    )
    if customer and is_udhaar_given and amount and amount > 0:
        if existing_pending:
            reply = _localized(
                language,
                "A previous change is still waiting for confirmation. Say yes to save or no to cancel it first.",
                "पिछला बदलाव अभी पुष्टि का इंतज़ार कर रहा है। पहले हाँ कहकर सेव करें या नहीं कहकर रद्द करें।",
                "முந்தைய மாற்றம் உறுதிப்பாட்டிற்காக காத்திருக்கிறது. முதலில் ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
            )
            return finish(reply, pending=existing_pending, confirmation_prompt=True)
        result = execute_tool_fn(db, shop, "record_customer_udhaar", {
            "customer_id": customer.id, "amount": float(amount),
        })
        reply = _localized(
            language,
            f"Prepared: record {_fmt_money(amount)} udhaar (credit) for {customer.name}. Say yes to save or no to cancel.",
            f"तैयार है: {customer.name} के नाम {_fmt_money(amount)} का उधार दर्ज करें। सेव करने के लिए हाँ कहें या नहीं।",
            f"தயார்: {customer.name} பெயரில் {_fmt_money(amount)} கடன் பதிவு செய்யவா? சேமிக்க ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
        )
        return finish(reply, pending=result, tool_results=[{"tool": "record_customer_udhaar", "result": result}],
                      destination="Customers", intent="record_customer_udhaar", confirmation_prompt=True)

    is_payment = any(k in lowered for k in (
        "paid", "payment", "collect", "received", "diya", "diye", "दिया", "दिए", "चुका", "பணம் கொடுத்த",
    ))
    if customer and is_payment and amount and amount > 0:
        if existing_pending:
            reply = _localized(
                language,
                "A previous change is still waiting for confirmation. Say yes to save or no to cancel it first.",
                "पिछला बदलाव अभी पुष्टि का इंतज़ार कर रहा है। पहले हाँ कहकर सेव करें या नहीं कहकर रद्द करें।",
                "முந்தைய மாற்றம் உறுதிப்பாட்டிற்காக காத்திருக்கிறது. முதலில் ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
            )
            return finish(reply, pending=existing_pending, confirmation_prompt=True)
        try:
            result = execute_tool_fn(db, shop, "record_customer_payment", {
                "customer_id": customer.id, "amount": float(amount),
            })
        except ValueError as exc:
            return finish(str(exc), pending=existing_pending, destination="Customers")
        reply = _localized(
            language,
            f"Prepared: record {_fmt_money(amount)} payment from {customer.name}. Say yes to save, no to cancel, or say a different amount.",
            f"तैयार है: {customer.name} से {_fmt_money(amount)} भुगतान दर्ज करें। सेव करने के लिए हाँ कहें, रद्द करने के लिए नहीं।",
            f"தயார்: {customer.name} இடமிருந்து {_fmt_money(amount)} பணம் பதிவு செய்யவா? சேமிக்க ஆம், ரத்து செய்ய இல்லை என்று சொல்லுங்கள்.",
        )
        return finish(reply, pending=result, tool_results=[{"tool": "record_customer_payment", "result": result}],
                      destination="Customers", intent="record_customer_payment", confirmation_prompt=True)

    # 3. Record a sale (e.g. "Ravi ko 2 Maggi cash mein becha" / "Sell 2 Maggi")
    product = _match_product(db, shop.id, text)
    is_sale = any(k in lowered for k in (
        "sell", "sold", "sale", "becha", "bechi", "becho", "बेचा", "बेची", "बिक्री", "விற்ற", "விற்பனை", "bill",
    ))
    if product and is_sale:
        if existing_pending:
            reply = _localized(
                language,
                "A previous change is still waiting for confirmation. Say yes to save or no to cancel it first.",
                "पिछला बदलाव अभी पुष्टि का इंतज़ार कर रहा है। पहले हाँ कहकर सेव करें या नहीं कहकर रद्द करें।",
                "முந்தைய மாற்றம் உறுதிப்பாட்டிற்காக காத்திருக்கிறது. முதலில் ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
            )
            return finish(reply, pending=existing_pending, confirmation_prompt=True)
        qty = amount if (amount and amount > 0) else Decimal("1")
        method = _payment_method(text)
        args = {"items": [{"product_id": product.id, "quantity": float(qty)}], "payment_method": method}
        if customer:
            args["customer_id"] = customer.id
        try:
            result = execute_tool_fn(db, shop, "create_sale", args)
        except ValueError as exc:
            return finish(str(exc), pending=existing_pending, destination="Sales")
        total = product.selling_price * qty
        reply = _localized(
            language,
            f"Prepared: sell {qty:g} {product.name} for {_fmt_money(total)} ({method}). Say yes to save or no to cancel.",
            f"तैयार है: {qty:g} {product.name}, कुल {_fmt_money(total)} ({method}) की बिक्री। सेव करने के लिए हाँ कहें या नहीं।",
            f"தயார்: {qty:g} {product.name}, மொத்தம் {_fmt_money(total)} ({method}) விற்பனை. சேமிக்க ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
        )
        return finish(reply, pending=result, tool_results=[{"tool": "create_sale", "result": result}],
                      destination="Sales", intent="create_sale", confirmation_prompt=True)

    # 4. Record an expense (e.g. "150 rupaye chai kharch" / "Record 200 expense for electricity")
    is_expense = any(k in lowered for k in (
        "expense", "spent", "kharch", "kharcha", "खर्च", "खर्चा", "செலவு",
    ))
    if is_expense and amount and amount > 0:
        if existing_pending:
            reply = _localized(
                language,
                "A previous change is waiting for confirmation. Say yes to save or no to cancel it first.",
                "पिछला बदलाव पुष्टि का इंतज़ार कर रहा है। पहले हाँ या नहीं कहें।",
                "முந்தைய மாற்றம் உறுதிப்பாட்டிற்காக காத்திருக்கிறது. முதலில் ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
            )
            return finish(reply, pending=existing_pending, confirmation_prompt=True)
        category = "General"
        for label, words in (
            ("Electricity", ("electricity", "bijli", "बिजली", "மின்சாரம்")),
            ("Tea & Snacks", ("chai", "tea", "चाय", "டீ")),
            ("Transport", ("transport", "delivery", "भाड़ा", "auto")),
            ("Rent", ("rent", "kiraya", "किराया", "வாடகை")),
        ):
            if any(w in lowered for w in words):
                category = label
                break
        result = execute_tool_fn(db, shop, "record_expense", {
            "category": category, "amount": float(amount), "payment_method": _payment_method(text), "notes": text[:120],
        })
        reply = _localized(
            language,
            f"Prepared: {_fmt_money(amount)} expense for {category}. Say yes to save or no to cancel.",
            f"तैयार है: {category} के लिए {_fmt_money(amount)} का खर्च। सेव करने के लिए हाँ कहें या नहीं।",
            f"தயார்: {category} செலவு {_fmt_money(amount)}. சேமிக்க ஆம் அல்லது இல்லை என்று சொல்லுங்கள்.",
        )
        return finish(reply, pending=result, tool_results=[{"tool": "record_expense", "result": result}],
                      destination="Expenses", intent="record_expense", confirmation_prompt=True)

    # 5. Customer udhaar / balance check
    if customer and any(k in lowered for k in ("udhaar", "udhar", "balance", "baaki", "due", "उधार", "बाकी", "கடன்", "பாக்கி", "kitna")):
        bal = customer_balance(db, shop.id, customer.id)
        reply = _localized(
            language,
            f"{customer.name}'s current udhaar balance is {_fmt_money(bal)}.",
            f"{customer.name} का अभी {_fmt_money(bal)} उधार बाकी है।",
            f"{customer.name} அவர்களின் தற்போதைய பாக்கி {_fmt_money(bal)}.",
        )
        return finish(reply, pending=existing_pending,
                      tool_results=[{"tool": "get_customer_balance", "result": {"customer": customer.name, "balance": str(bal)}}],
                      destination="Customers", intent="get_customer_balance")

    if any(k in lowered for k in ("udhaar", "udhar", "outstanding", "baaki", "उधार", "बाकी", "கடன்", "customer", "grahak", "ग्राहक")):
        result = execute_tool_fn(db, shop, "get_outstanding_customers", {})
        if not result:
            reply = _localized(
                language,
                "No customers have pending udhaar right now.",
                "अभी किसी भी ग्राहक का उधार बाकी नहीं है।",
                "தற்போது எந்த வாடிக்கையாளருக்கும் பாக்கி இல்லை.",
            )
        else:
            parts = ", ".join(f"{c['name']} {_fmt_money(c['balance'])}" for c in result[:4])
            reply = _localized(
                language,
                f"Pending udhaar: {parts}.",
                f"बाकी उधार: {parts}।",
                f"நிலுவை பாக்கி: {parts}.",
            )
        return finish(reply, pending=existing_pending,
                      tool_results=[{"tool": "get_outstanding_customers", "result": result}],
                      destination="Customers", intent="get_outstanding_customers")

    # 6. Product stock / low stock check
    if any(k in lowered for k in ("low stock", "kam stock", "कम स्टॉक", "reorder", "खत्म", "குறைவான")):
        low = execute_tool_fn(db, shop, "get_low_stock_products", {})
        if not low:
            reply = _localized(
                language,
                "All products are above minimum stock right now.",
                "अभी सभी सामान पर्याप्त स्टॉक में हैं।",
                "தற்போது அனைத்து பொருட்களும் போதுமான இருப்பில் உள்ளன.",
            )
        else:
            names = ", ".join(f"{p['name']} ({p['stock']} {p['unit']})" for p in low[:4])
            reply = _localized(
                language,
                f"Low stock items: {names}.",
                f"कम स्टॉक वाले सामान: {names}।",
                f"குறைவான இருப்பு உள்ள பொருட்கள்: {names}.",
            )
        return finish(reply, pending=existing_pending,
                      tool_results=[{"tool": "get_low_stock_products", "result": low}],
                      destination="Inventory", intent="get_low_stock_products")

    if product or any(k in lowered for k in ("stock", "inventory", "स्टॉक", "सामान", "இருப்பு")):
        if product:
            reply = _localized(
                language,
                f"{product.name} has {product.stock:g} {product.unit} in stock at {_fmt_money(product.selling_price)} each.",
                f"{product.name} के {product.stock:g} {product.unit} स्टॉक में हैं, कीमत {_fmt_money(product.selling_price)} प्रति {product.unit} है।",
                f"{product.name} {product.stock:g} {product.unit} இருப்பில் உள்ளது, விலை {_fmt_money(product.selling_price)}.",
            )
            return finish(reply, pending=existing_pending,
                          tool_results=[{"tool": "get_inventory", "result": [{"name": product.name, "stock": str(product.stock)}]}],
                          destination="Inventory", intent="get_inventory")
        items = execute_tool_fn(db, shop, "get_inventory", {})
        top = ", ".join(f"{p['name']} ({p['stock']})" for p in items[:5])
        reply = _localized(
            language,
            f"You have {len(items)} items in stock, including {top}.",
            f"दुकान में {len(items)} सामान हैं, जैसे {top}।",
            f"கடையில் {len(items)} பொருட்கள் உள்ளன: {top}.",
        )
        return finish(reply, pending=existing_pending,
                      tool_results=[{"tool": "get_inventory", "result": items}],
                      destination="Inventory", intent="get_inventory")

    # 7. Daily / weekly sales & earnings briefing
    if any(k in lowered for k in (
        "weekly", "week", "hafte", "हफ्ते", "सप्ताह", "வாரம்",
    )):
        start, end = date_window(7)
        s = calculate_summary(db, shop.id, start, end)
        reply = _localized(
            language,
            f"Last 7 days: sales {_fmt_money(s['sales'])}, expenses {_fmt_money(s['expenses'])}, estimated earnings {_fmt_money(s['net_operating_earnings'])}.",
            f"पिछले 7 दिन: बिक्री {_fmt_money(s['sales'])}, खर्च {_fmt_money(s['expenses'])}, अनुमानित कमाई {_fmt_money(s['net_operating_earnings'])}।",
            f"கடந்த 7 நாட்கள்: விற்பனை {_fmt_money(s['sales'])}, செலவு {_fmt_money(s['expenses'])}, நிகர வருமானம் {_fmt_money(s['net_operating_earnings'])}.",
        )
        return finish(reply, pending=existing_pending,
                      tool_results=[{"tool": "get_weekly_summary", "result": s}],
                      destination="Reports", intent="get_weekly_summary")

    if any(k in lowered for k in (
        "today", "daily", "summary", "earning", "profit", "sales", "aaj", "kamai", "bikri",
        "आज", "कमाई", "बिक्री", "मुनाफा", "हिसाब", "இன்று", "வருமானம்", "விற்பனை", "briefing",
    )):
        start, end = date_window(1)
        s = calculate_summary(db, shop.id, start, end)
        reply = _localized(
            language,
            f"Today's sales are {_fmt_money(s['sales'])} across {s['sale_count']} sale(s), expenses {_fmt_money(s['expenses'])}, estimated earnings {_fmt_money(s['net_operating_earnings'])}.",
            f"आज की कुल बिक्री {_fmt_money(s['sales'])} ({s['sale_count']} बिक्री), खर्च {_fmt_money(s['expenses'])} और अनुमानित कमाई {_fmt_money(s['net_operating_earnings'])} है।",
            f"இன்றைய விற்பனை {_fmt_money(s['sales'])} ({s['sale_count']} விற்பனை), செலவு {_fmt_money(s['expenses'])}, நிகர வருமானம் {_fmt_money(s['net_operating_earnings'])}.",
        )
        return finish(reply, pending=existing_pending,
                      tool_results=[{"tool": "get_daily_summary", "result": s}],
                      destination="Reports", intent="get_daily_summary")

    # 8. Supplier balance
    if any(k in lowered for k in ("supplier", "kumar", "सप्लायर", "ஆதார")):
        suppliers = db.scalars(select(models.Supplier).where(models.Supplier.shop_id == shop.id)).all()
        if suppliers:
            parts = ", ".join(f"{s.name} {_fmt_money(supplier_balance(db, shop.id, s.id))}" for s in suppliers[:3])
            reply = _localized(
                language,
                f"Supplier payables: {parts}.",
                f"सप्लायर बकाया: {parts}।",
                f"சப்ளையர் நிலுவை: {parts}.",
            )
            return finish(reply, pending=existing_pending, destination="Suppliers", intent="search_supplier")

    # 9. Helpful voice guidance
    reply = _localized(
        language,
        "I can check today's earnings, check stock like Maggi, record a sale, collect Sita's udhaar, or open the customer translator. What would you like to do?",
        "मैं आज की कमाई बता सकता हूँ, मैगी का स्टॉक जाँच सकता हूँ, बिक्री या सीता का उधार दर्ज कर सकता हूँ, या ग्राहक अनुवादक खोल सकता हूँ। बताइए क्या करें?",
        "இன்றைய வருமானம், பொருள் இருப்பு, விற்பனை பதிவு, பாக்கி வசூல் அல்லது வாடிக்கையாளர் மொழிபெயர்ப்பைச் செய்யலாம். என்ன செய்ய வேண்டும்?",
    )
    return finish(reply, pending=existing_pending, intent="clarification")
