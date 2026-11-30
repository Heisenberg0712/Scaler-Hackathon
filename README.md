# KaamSaathi — Voice-First Kirana Counter

**Your shop. Your language. Just speak.**

KaamSaathi is a **voice-first AI counter companion** built for India's neighbourhood kirana shops. Instead of navigating menus and forms, shopkeepers run their daily counter completely hands-free in **Hindi, English, or Tamil** — recording sales, tracking udhaar (credit), purchasing stock from suppliers, checking live earnings, and translating live conversations with customers who speak a different language.

---

## Quickstart (`docker compose up`)

Runs out of the box with **zero external API keys required** (open-source `faster-whisper` weights are packaged in the backend Docker image):

```bash
docker compose up --build
```

Open **http://localhost:3000** — the app opens directly into the pre-seeded **Apna Kirana** voice counter with no login wall.

### Optional: Run with Sarvam AI (`SARVAM_KEY`)

To use the **Sarvam AI** Indian voice & LLM stack, set `SARVAM_KEY` (or `SARVAM_API_KEY`) in your environment or a local `.env` file before starting:

```powershell
$env:SARVAM_KEY = "your-sarvam-key"
docker compose up --build
```

You can also switch between **Sarvam AI** and **Local Open-Source** live from the header toggle without restarting Docker — each stack stays strictly paired end-to-end.

---

## What We Built for This Round

- **Hands-Free Voice Counter**: Continuous voice loop (speak → pause auto-submits → spoken reply → resumes listening) with an animated Voice Orb and live-updating **Today's Sales**, **Net Earnings**, **Udhaar Dues**, **Live Stock**, **Customers**, and **Suppliers** panels.
- **Autonomous Mode + Voice/Manual Undo**:
  - **Confirm Mode (default)**: Reads back the exact transaction summary and listens for *"हाँ / Yes"*, *"नहीं / No"*, or a corrected amount.
  - **Autonomous Mode (`Autonomous: ON`)**: Executes voice transactions immediately without interruption, paired with instant **Voice Undo** (*"Undo"* / *"वापस करो"*) and a one-click **Undo** bar that atomically restores stock and ledgers.
- **Single-Turn Compound Shop Actions**:
  - **New Customer + Udhaar**: *"पंकज को 350 रुपये का उधार दिया"* atomically creates Pankaj and records ₹350 udhaar in one step.
  - **New Supplier + Stock Purchase**: *"दो ब्रेड के पैकेट खरीदे, 40 रुपये प्रति यूनिट, राम सप्लायर्स से"* atomically creates Ram Suppliers, records the purchase, and increments Bread stock.
- **Cross-Script Name Deduplication**: Phonetic Devanagari/Tamil/Latin matching ensures *"Vikas"* and *"विकास"* (or *"Ram Suppliers"* and *"राम सप्लायर्स"*) resolve to the same record and never duplicate.
- **Rich Business Query Tools**: Ask for daily/weekly earnings, product stock, low-stock alerts, customer/supplier counts, itemised purchase history, udhaar ledgers, and expenses purely by voice.
- **Voice-Triggered Bilingual Customer Translator**: Say *"ग्राहक से बात करनी है"* or *"Open customer translator"* to flip into hands-free two-way translation (auto-detects customer language, translates and speaks back and forth between Hindi, English, and Tamil).

---

## Try Saying (Hindi / English / Tamil)

| Action | Example Voice Command |
|---|---|
| Daily briefing | *"आज की कमाई कितनी हुई?"* / *"How much did I earn today?"* |
| Record a sale | *"2 मैगी कैश में बेचा"* / *"Sold 2 Maggi for cash"* |
| Give udhaar (existing or new customer) | *"पंकज को 350 रुपये का उधार दिया"* |
| Collect udhaar | *"सीता ने 200 रुपये उधार दिए"* / *"Sita paid 200 rupees udhaar"* |
| Buy stock (existing or new supplier) | *"दो ब्रेड खरीदे 40 रुपये प्रति यूनिट राम सप्लायर्स से"* |
| Ask supplier / purchase history | *"हमारे पास कितने सप्लायर्स हैं?"* / *"राम सप्लायर्स की खरीद दिखाओ"* |
| Undo last saved action | *"Undo"* / *"वापस करो"* |
| Open customer translator | *"ग्राहक से बात करनी है"* / *"Open customer translator"* |

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Frontend** | Next.js 16 (App Router, Turbopack), React 19, TypeScript, Tailwind CSS, Web Audio API (`MediaRecorder` + RMS silence detection) |
| **Backend** | FastAPI, SQLAlchemy 2, Alembic, SQLite (zero-config persistent demo DB), Pydantic v2, PyJWT + bcrypt |
| **Sarvam AI Stack** *(optional, via `SARVAM_KEY`)* | `saaras:v4` (STT) · `sarvam-105b` (Tool-calling LLM) · `bulbul:v4-flash` (TTS) · `sarvam-translate:v1` (Translation) |
| **Local Open-Source Stack** *(zero API keys)* | `faster-whisper` `base` int8 CPU (STT + auto language ID, pre-baked in Docker) · Built-in Multilingual Kirana NLU Router · `edge-tts` + browser `speechSynthesis` fallback (TTS) · `deep-translator` |
| **Infrastructure** | Docker & Docker Compose (`frontend:3000` + `backend:8000` with healthcheck and persistent volume) |

---

## Architecture

```text
Browser (Next.js :3000 — Voice Orb + Live Shop Pulse + Bilingual Translator)
   │  /api/* proxy (server-side rewrite via BACKEND_API_URL)
   ▼
FastAPI Backend (:8000)
   ├── Strictly Paired Voice & AI Layer (Sarvam AI  ⇄  Local Open-Source)
   │     ├── STT: saaras:v4  |  faster-whisper (pre-baked)
   │     ├── LLM: sarvam-105b (native tools)  |  Local Multilingual Kirana NLU
   │     ├── TTS: bulbul:v4-flash  |  edge-tts (+ browser fallback)
   │     └── Translation: sarvam-translate:v1  |  deep-translator
   └── Transactional Shop Engine (SQLite + Alembic)
         └── Atomic Sales, Purchases, Udhaar Ledgers, Cross-Script Dedup, Autonomous + Undo
```

---

## Verification

```bash
# Run full backend test suite (125 tests) inside Docker
docker compose run --rm -e PYTHONPATH=/app -v "${PWD}/backend/tests:/app/tests:ro" backend python -m pytest -q tests

# Frontend typecheck and production build
npm run typecheck
npm run build
```
