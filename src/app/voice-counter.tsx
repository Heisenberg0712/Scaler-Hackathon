"use client";

import {
  AlertTriangle, Boxes, Check, CheckCircle2, Languages, Mic,
  Pause, RefreshCw, RotateCcw, Send, Sparkles, Square, Store, TrendingUp, Users, Volume2, X, Zap,
} from "lucide-react";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import Translator from "./translator";
import { useVoiceSession } from "./use-voice-session";
import { errorDetailMessage, playbackStopReason, waitForPlayback } from "./voice-helpers";
import "./voice-counter.css";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "";

type Language = "hi-IN" | "en-IN" | "ta-IN";
type VoiceMode = "counter" | "translator";
type Product = { id: string; name: string; unit: string; stock: string; min_stock: string; selling_price: string };
type Customer = { id: string; name: string; phone?: string; balance: string };
type Supplier = { id: string; name: string; phone?: string; balance: string };
type Summary = {
  sales: string;
  expenses: string;
  net_operating_earnings: string;
  sale_count: number;
  low_stock_count: number;
  customer_dues: string;
};
type Pending = { action_id: string; summary: string; confirmation_required: boolean };
type ExecutedAction = { action_id: string; summary: string; action_type?: string };
type ChatLine = { id: number; role: "user" | "assistant"; text: string };
type ProviderStatus = {
  mode: "sarvam" | "local";
  selected?: "auto" | "sarvam" | "local";
  sarvam_configured: boolean;
  available_modes?: ("sarvam" | "local")[];
  stt: string;
  stt_model: string;
  tts?: string;
  llm: string;
  translation?: string;
};

const LANG_OPTIONS: { code: Language; label: string }[] = [
  { code: "hi-IN", label: "हिन्दी" },
  { code: "en-IN", label: "English" },
  { code: "ta-IN", label: "தமிழ்" },
];

const SAMPLE_PROMPTS: Record<Language, string[]> = {
  "hi-IN": [
    "आज की कमाई कितनी हुई?",
    "2 मैगी कैश में बेचा",
    "सीता ने 200 रुपये उधार दिए",
    "नया ग्राहक रमेश जोड़ो",
    "ग्राहक से बात करनी है",
  ],
  "en-IN": [
    "How much did I earn today?",
    "Sold 2 Maggi for cash",
    "Sita paid 200 rupees udhaar",
    "Add new customer Ramesh",
    "Open customer translator",
  ],
  "ta-IN": [
    "இன்றைய வருமானம் எவ்வளவு?",
    "2 மேகி பணமாக விற்றேன்",
    "சீதா 200 ரூபாய் பணம் கொடுத்தார்",
    "புதிய வாடிக்கையாளர் ரமேஷ் சேர்க்கவும்",
    "வாடிக்கையாளர் மொழிபெயர்ப்பு",
  ],
};

function rupees(value: string | number | undefined) {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(Number(value || 0));
}

async function apiRequest<T>(path: string, token: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers || {});
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, { ...options, headers });
  } catch {
    throw new Error("Cannot connect to KaamSaathi backend on port 8000.");
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null);
    const detail = body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
    throw new Error(errorDetailMessage(detail, `Request failed (${response.status}).`));
  }
  if (response.headers.get("content-type")?.includes("application/json")) return response.json() as Promise<T>;
  return response as T;
}

function speakWithBrowser(text: string, language: string, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window) || signal?.aborted) {
      resolve();
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = language;
      const done = () => resolve();
      utterance.onend = done;
      utterance.onerror = done;
      signal?.addEventListener("abort", () => { window.speechSynthesis.cancel(); resolve(); }, { once: true });
      window.speechSynthesis.speak(utterance);
    } catch {
      resolve();
    }
  });
}

export default function VoiceCounter({ onOpenFullApp: _onOpenFullApp }: { onOpenFullApp: () => void }) {
  const [token, setToken] = useState("");
  const [shopName, setShopName] = useState("Apna Kirana");
  const [language, setLanguage] = useState<Language>("hi-IN");
  const [mode, setMode] = useState<VoiceMode>("counter");
  const [provider, setProvider] = useState<ProviderStatus | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [customers, setCustomers] = useState<Customer[]>([]);
  const [suppliers, setSuppliers] = useState<Supplier[]>([]);
  const [pulseTab, setPulseTab] = useState<"inventory" | "udhaar" | "suppliers">("inventory");
  const [flashKpi, setFlashKpi] = useState(false);
  const [autonomous, setAutonomous] = useState(false);
  const [lastExecuted, setLastExecuted] = useState<ExecutedAction | null>(null);

  const [conversationId, setConversationId] = useState("");
  const [messages, setMessages] = useState<ChatLine[]>([
    {
      id: 1,
      role: "assistant",
      text: "नमस्ते! मैं कामसाथी हूँ। माइक दबाएं और बोलें — आज की कमाई, बिक्री, उधार, सप्लायर या ग्राहक से अनुवाद।",
    },
  ]);
  const [pending, setPending] = useState<Pending | null>(null);
  const [typedText, setTypedText] = useState("");
  const [orbState, setOrbState] = useState<"idle" | "listening" | "thinking" | "speaking">("idle");
  const [error, setError] = useState("");
  const [booting, setBooting] = useState(true);
  const [audioUrl, setAudioUrl] = useState("");

  const audioRef = useRef<HTMLAudioElement>(null);
  const chatEndRef = useRef<HTMLDivElement>(null);
  const msgCounter = useRef(2);
  const languageRef = useRef<Language>(language);
  languageRef.current = language;
  const autonomousRef = useRef(autonomous);
  autonomousRef.current = autonomous;
  const conversationRef = useRef(conversationId);
  conversationRef.current = conversationId;
  const tokenRef = useRef(token);
  tokenRef.current = token;

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages, pending, lastExecuted]);

  useEffect(() => () => { if (audioUrl) URL.revokeObjectURL(audioUrl); }, [audioUrl]);

  const refreshShopData = useCallback(async (authToken: string, highlight = false) => {
    const [sum, prods, custs, supps] = await Promise.all([
      apiRequest<Summary>("/api/dashboard/summary", authToken),
      apiRequest<Product[]>("/api/products", authToken),
      apiRequest<Customer[]>("/api/customers", authToken),
      apiRequest<Supplier[]>("/api/suppliers", authToken),
    ]);
    setSummary(sum);
    setProducts(prods);
    setCustomers(custs);
    setSuppliers(supps);
    if (highlight) {
      setFlashKpi(true);
      window.setTimeout(() => setFlashKpi(false), 1200);
    }
  }, []);

  useEffect(() => {
    let active = true;
    async function boot() {
      try {
        const [statusRes, demoRes] = await Promise.all([
          apiRequest<ProviderStatus>("/api/voice/status", "").catch(() => null),
          apiRequest<{ access_token: string; shop: { name: string } }>("/api/auth/demo", "", { method: "POST" }),
        ]);
        if (!active) return;
        if (statusRes) setProvider(statusRes);
        setToken(demoRes.access_token);
        setShopName(demoRes.shop.name || "Apna Kirana");
        await refreshShopData(demoRes.access_token);
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Could not connect to backend.");
      } finally {
        if (active) setBooting(false);
      }
    }
    void boot();
    return () => { active = false; };
  }, [refreshShopData]);

  const playReplyAudio = useCallback(async (text: string, lang: Language, signal?: AbortSignal): Promise<string | null> => {
    const authToken = tokenRef.current;
    if (!authToken || signal?.aborted) return null;
    setOrbState("speaking");
    try {
      const response = await apiRequest<Response>("/api/voice/speak", authToken, {
        method: "POST",
        body: JSON.stringify({ text, language: lang }),
        signal,
      });
      const blob = await response.blob();
      if (signal?.aborted) return "";
      const url = URL.createObjectURL(blob);
      flushSync(() => setAudioUrl(url));
      const el = audioRef.current;
      if (!el) return null;
      const result = await waitForPlayback(el, signal);
      return result.ok ? null : playbackStopReason(result);
    } catch {
      // Offline / zero-key fallback: speak natively via browser SpeechSynthesis so voice loop continues.
      await speakWithBrowser(text, lang, signal);
      return null;
    } finally {
      setOrbState("idle");
    }
  }, []);

  const handleUtterance = useCallback(async (text: string, signal?: AbortSignal): Promise<string | null> => {
    const authToken = tokenRef.current;
    const cleaned = text.trim();
    if (!authToken || !cleaned) return null;
    setError("");
    setMessages((prev) => [...prev, { id: msgCounter.current++, role: "user", text: cleaned }]);
    setOrbState("thinking");
    try {
      const data = await apiRequest<{
        text: string;
        language: Language;
        conversation_id: string;
        pending_action: Pending | null;
        executed_action?: ExecutedAction | null;
        undone_action?: ExecutedAction | null;
        destination?: string | null;
        intent?: string;
      }>("/api/assistant/respond", authToken, {
        method: "POST",
        body: JSON.stringify({
          message: cleaned,
          language: languageRef.current,
          conversation_id: conversationRef.current || null,
          autonomous: autonomousRef.current,
        }),
        signal,
      });
      if (signal?.aborted) return "";
      setConversationId(data.conversation_id);
      setPending(data.pending_action);
      if (data.executed_action) setLastExecuted(data.executed_action);
      if (data.intent === "undo" || data.undone_action) setLastExecuted(null);
      setMessages((prev) => [...prev, { id: msgCounter.current++, role: "assistant", text: data.text }]);
      const committed = data.intent === "confirm" || Boolean(data.executed_action) || data.intent === "undo";
      await refreshShopData(authToken, committed);
      if (data.destination === "Customers") setPulseTab("udhaar");
      if (data.destination === "Suppliers") setPulseTab("suppliers");
      if (data.destination === "Inventory") setPulseTab("inventory");
      if (data.destination === "Translator") {
        await playReplyAudio(data.text, data.language || languageRef.current, signal);
        setMode("translator");
        return "";
      }
      return await playReplyAudio(data.text, data.language || languageRef.current, signal);
    } catch (err) {
      if (signal?.aborted) return "";
      const msg = err instanceof Error ? err.message : "Could not process that voice command.";
      setError(msg);
      setOrbState("idle");
      return msg;
    }
  }, [playReplyAudio, refreshShopData]);

  const voiceSession = useVoiceSession(async (blob, signal) => {
    const authToken = tokenRef.current;
    if (!authToken) return "Shop session is still loading.";
    setOrbState("thinking");
    setError("");
    try {
      const form = new FormData();
      form.append("file", blob, blob.type.includes("mp4") ? "counter.mp4" : "counter.webm");
      form.append("language", languageRef.current);
      const stt = await apiRequest<{ transcript: string }>("/api/voice/transcribe", authToken, {
        method: "POST",
        body: form,
        signal,
      });
      if (signal.aborted) return "";
      return await handleUtterance(stt.transcript, signal);
    } catch (err) {
      if (signal.aborted) return "";
      const msg = err instanceof Error ? err.message : "Speech recognition failed.";
      setError(msg);
      setOrbState("idle");
      return msg;
    }
  });

  const effectiveOrbState = voiceSession.listening ? "listening" : orbState;

  function toggleVoice() {
    if (voiceSession.active) {
      voiceSession.stop();
      audioRef.current?.pause();
      setOrbState("idle");
    } else {
      setError("");
      void voiceSession.start();
    }
  }

  async function confirmOrCancel(action: "confirm" | "cancel") {
    if (!pending || !token) return;
    const wasHandsFree = voiceSession.active;
    if (wasHandsFree) voiceSession.stop();
    audioRef.current?.pause();
    setError("");
    setOrbState("thinking");
    try {
      await apiRequest(`/api/assistant/${action}`, token, {
        method: "POST",
        body: JSON.stringify({ action_id: pending.action_id, confirmed: action === "confirm" }),
      });
      const reply = action === "confirm"
        ? (language === "hi-IN" ? "हो गया! रिकॉर्ड सेव हो गया है।" : language === "ta-IN" ? "முடிந்தது! பதிவு சேமிக்கப்பட்டது." : "Done! Your shop record has been saved.")
        : (language === "hi-IN" ? "रद्द कर दिया। कोई बदलाव नहीं हुआ।" : language === "ta-IN" ? "ரத்து செய்யப்பட்டது." : "Cancelled. Nothing was changed.");
      const confirmedAction = action === "confirm" ? { action_id: pending.action_id, summary: pending.summary } : null;
      setPending(null);
      if (confirmedAction) setLastExecuted(confirmedAction);
      setMessages((prev) => [...prev, { id: msgCounter.current++, role: "assistant", text: reply }]);
      await refreshShopData(token, action === "confirm");
      await playReplyAudio(reply, language);
      if (wasHandsFree) void voiceSession.start();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update pending action.");
      setOrbState("idle");
      if (wasHandsFree) void voiceSession.start();
    }
  }

  async function undoLast() {
    if (!token) return;
    const wasHandsFree = voiceSession.active;
    if (wasHandsFree) voiceSession.stop();
    audioRef.current?.pause();
    setError("");
    setOrbState("thinking");
    try {
      const undone = await apiRequest<{ summary: string }>("/api/assistant/undo", token, {
        method: "POST",
        body: JSON.stringify({ action_id: lastExecuted?.action_id || null }),
      });
      const reply = language === "hi-IN"
        ? `वापस ले लिया गया: ${undone.summary}`
        : language === "ta-IN"
        ? `மீளப்பெறப்பட்டது: ${undone.summary}`
        : `Undone: ${undone.summary}`;
      setLastExecuted(null);
      setMessages((prev) => [...prev, { id: msgCounter.current++, role: "assistant", text: reply }]);
      await refreshShopData(token, true);
      await playReplyAudio(reply, language);
      if (wasHandsFree) void voiceSession.start();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not undo the last action.");
      setOrbState("idle");
      if (wasHandsFree) void voiceSession.start();
    }
  }

  async function runChipOrTyped(text: string) {
    const wasHandsFree = voiceSession.active;
    if (wasHandsFree) voiceSession.stop();
    audioRef.current?.pause();
    await handleUtterance(text);
    if (wasHandsFree) void voiceSession.start();
  }

  function submitTyped(event: FormEvent) {
    event.preventDefault();
    if (!typedText.trim()) return;
    const text = typedText;
    setTypedText("");
    void runChipOrTyped(text);
  }

  function switchLanguage(next: Language) {
    setLanguage(next);
    if (token) {
      void apiRequest("/api/shop", token, {
        method: "PATCH",
        body: JSON.stringify({ language: next }),
      }).catch(() => {});
    }
  }

  async function switchProvider(next: "sarvam" | "local") {
    if (!token || provider?.mode === next) return;
    setError("");
    try {
      const updated = await apiRequest<ProviderStatus>("/api/voice/provider", token, {
        method: "POST",
        body: JSON.stringify({ mode: next }),
      });
      setProvider(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not switch model stack.");
    }
  }

  function switchMode(next: VoiceMode) {
    if (next === "translator" && voiceSession.active) {
      voiceSession.stop();
    }
    audioRef.current?.pause();
    setOrbState("idle");
    setMode(next);
  }

  return (
    <div className="vc-page">
      <audio ref={audioRef} src={audioUrl || undefined} hidden />

      <header className="vc-header">
        <div className="vc-brand">
          <div className="brand-mark"><Store size={20} /></div>
          <div>
            <div className="vc-brand-title">KaamSaathi</div>
            <div className="vc-brand-sub">{shopName} · Voice-First Counter</div>
          </div>
        </div>

        <div className="vc-header-controls">
          <div className="vc-seg" role="tablist" aria-label="Voice workflow mode">
            <button
              type="button"
              className={`vc-seg-btn ${mode === "counter" ? "active" : ""}`}
              onClick={() => switchMode("counter")}
            >
              <Mic size={14} /> Voice Counter
            </button>
            <button
              type="button"
              className={`vc-seg-btn ${mode === "translator" ? "active" : ""}`}
              onClick={() => switchMode("translator")}
            >
              <Languages size={14} /> Customer Translator
            </button>
          </div>

          <div className="vc-seg" role="group" aria-label="Shopkeeper language">
            {LANG_OPTIONS.map((item) => (
              <button
                key={item.code}
                type="button"
                className={`vc-seg-btn ${language === item.code ? "active" : ""}`}
                onClick={() => switchLanguage(item.code)}
              >
                {item.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            className={`vc-auto-btn ${autonomous ? "on" : ""}`}
            onClick={() => setAutonomous((prev) => !prev)}
            title="When ON, voice actions execute immediately without asking for confirmation. Say 'Undo' anytime to reverse."
          >
            <Zap size={13} />
            {autonomous ? "Autonomous: ON" : "Autonomous: OFF"}
          </button>

          {provider && (
            <div
              className="vc-seg"
              role="group"
              aria-label="AI model stack"
              title={`Active paired stack: STT=${provider.stt_model} · LLM=${provider.llm} · TTS=${provider.tts || provider.mode}`}
            >
              <button
                type="button"
                className={`vc-seg-btn ${provider.mode === "sarvam" ? "active" : ""}`}
                disabled={!provider.sarvam_configured}
                title={provider.sarvam_configured ? "Sarvam AI stack (Saaras + Sarvam-105B + Bulbul + Translate)" : "Set SARVAM_KEY in backend to enable Sarvam AI"}
                onClick={() => void switchProvider("sarvam")}
              >
                <Sparkles size={13} /> Sarvam AI
              </button>
              <button
                type="button"
                className={`vc-seg-btn ${provider.mode === "local" ? "active" : ""}`}
                title="Local Open-Source stack (faster-whisper + Local NLU + edge-tts + deep-translator)"
                onClick={() => void switchProvider("local")}
              >
                Local Open-Source
              </button>
            </div>
          )}
        </div>
      </header>

      <main className="vc-main">
        {booting ? (
          <div className="vc-stage" style={{ alignItems: "center", padding: "60px 24px" }}>
            <RefreshCw size={26} className="animate-spin" color="#176444" />
            <div className="vc-status-title">Starting Apna Kirana Voice Counter…</div>
          </div>
        ) : mode === "translator" ? (
          <Translator
            token={token}
            preferredLanguage={language}
            apiRequest={apiRequest}
            onExit={() => switchMode("counter")}
          />
        ) : (
          <div className="vc-grid">
            {/* LEFT: VOICE-FIRST STAGE */}
            <section className="vc-stage" aria-label="Voice assistant stage">
              <div className="vc-orb-area">
                <div className={`vc-orb-wrap ${effectiveOrbState}`}>
                  <div className="vc-orb-ring" />
                  <div className="vc-orb-ring ring-2" />
                  <button
                    type="button"
                    className={`vc-orb ${effectiveOrbState}`}
                    onClick={toggleVoice}
                    aria-label={voiceSession.active ? "Stop hands-free voice session" : "Start hands-free voice session"}
                  >
                    {voiceSession.active ? <Square size={28} /> : <Mic size={32} />}
                    <span className="vc-orb-label">
                      {effectiveOrbState === "listening" ? "Listening"
                        : effectiveOrbState === "thinking" ? "Thinking"
                        : effectiveOrbState === "speaking" ? "Speaking"
                        : "Tap to Speak"}
                    </span>
                  </button>
                </div>

                <div className="vc-status-title">
                  {effectiveOrbState === "listening"
                    ? "Speak naturally — I'm listening"
                    : effectiveOrbState === "thinking"
                    ? "Understanding your shop request…"
                    : effectiveOrbState === "speaking"
                    ? "KaamSaathi is replying…"
                    : "Your shop. Your language. Just speak."}
                </div>
                <div className="vc-status-sub">
                  {voiceSession.active
                    ? (voiceSession.status || "Hands-free active · pauses automatically send your turn.")
                    : "Tap the orb for continuous hands-free conversation — check earnings, record sales/udhaar, confirm by voice, or open Customer Translator."}
                </div>

                {voiceSession.active && (
                  <div className="vc-orb-actions">
                    {voiceSession.listening && (
                      <button type="button" className="button button-primary" onClick={voiceSession.finishTurn}>
                        <Send size={14} /> Send turn now
                      </button>
                    )}
                    <button type="button" className="button button-secondary" onClick={toggleVoice}>
                      <Pause size={14} /> Stop hands-free
                    </button>
                  </div>
                )}
              </div>

              {error && <div className="vc-error" role="alert">{error}</div>}

              {pending && (
                <div className="vc-pending-card" role="region" aria-label="Confirm pending shop action">
                  <div className="vc-pending-head">
                    <span className="vc-pending-tag">
                      <AlertTriangle size={14} /> Awaiting Voice Confirmation
                    </span>
                  </div>
                  <div className="vc-pending-summary">{pending.summary}</div>
                  <div className="vc-pending-hint">
                    Just say <strong>“Haan / Yes”</strong> to save, <strong>“Nahi / No”</strong> to cancel, or say a new amount.
                  </div>
                  <div className="vc-pending-btns">
                    <button type="button" className="button button-primary" onClick={() => void confirmOrCancel("confirm")}>
                      <Check size={15} /> Confirm & Save
                    </button>
                    <button type="button" className="button button-danger" onClick={() => void confirmOrCancel("cancel")}>
                      <X size={15} /> Cancel
                    </button>
                  </div>
                </div>
              )}

              {lastExecuted && !pending && (
                <div className="vc-undo-bar" role="status">
                  <div className="vc-undo-text">
                    <strong><CheckCircle2 size={14} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />Saved: {lastExecuted.summary}</strong>
                    <small>Made a mistake? Tap Undo or simply say “Undo” / “वापस करो”.</small>
                  </div>
                  <button type="button" className="button button-secondary" onClick={() => void undoLast()}>
                    <RotateCcw size={14} /> Undo
                  </button>
                </div>
              )}

              <div className="vc-prompts">
                <div className="vc-prompts-label">Try saying (or tap to demo)</div>
                <div className="vc-prompt-chips">
                  {SAMPLE_PROMPTS[language].map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      className="vc-chip"
                      onClick={() => void runChipOrTyped(prompt)}
                    >
                      <Mic size={12} /> {prompt}
                    </button>
                  ))}
                </div>
              </div>

              <div className="vc-chat" aria-live="polite">
                {messages.map((line) => (
                  <div key={line.id} className={`vc-msg ${line.role}`}>
                    <span style={{ flex: 1 }}>{line.text}</span>
                    {line.role === "assistant" && (
                      <button
                        type="button"
                        className="vc-replay-btn"
                        aria-label="Replay spoken reply"
                        onClick={() => void playReplyAudio(line.text, language)}
                      >
                        <Volume2 size={13} />
                      </button>
                    )}
                  </div>
                ))}
                <div ref={chatEndRef} />
              </div>

              <form className="vc-input-row" onSubmit={submitTyped}>
                <input
                  className="vc-input"
                  value={typedText}
                  onChange={(e) => setTypedText(e.target.value)}
                  placeholder="No mic right now? Type what you'd say (e.g. '2 Maggi cash mein becha')…"
                  aria-label="Type a voice command fallback"
                />
                <button type="submit" className="button button-primary" disabled={!typedText.trim()}>
                  <Send size={14} /> Send
                </button>
              </form>
            </section>

            {/* RIGHT: LIVE SHOP PULSE */}
            <aside className="vc-pulse-col" aria-label="Live shop state">
              <div className="vc-kpis">
                <div className={`vc-kpi ${flashKpi ? "flash" : ""}`}>
                  <div className="vc-kpi-label">Today&apos;s Sales <TrendingUp size={14} color="#176444" /></div>
                  <div className="vc-kpi-val">{rupees(summary?.sales)}</div>
                </div>
                <div className={`vc-kpi ${flashKpi ? "flash" : ""}`}>
                  <div className="vc-kpi-label">Net Earnings <CheckCircle2 size={14} color="#176444" /></div>
                  <div className="vc-kpi-val">{rupees(summary?.net_operating_earnings)}</div>
                </div>
                <div className={`vc-kpi ${flashKpi ? "flash" : ""}`}>
                  <div className="vc-kpi-label">Udhaar Dues <Users size={14} color="#b97721" /></div>
                  <div className="vc-kpi-val">{rupees(summary?.customer_dues)}</div>
                </div>
                <div className="vc-kpi">
                  <div className="vc-kpi-label">Low Stock <Boxes size={14} color="#c35349" /></div>
                  <div className="vc-kpi-val">{summary?.low_stock_count ?? 0}</div>
                </div>
              </div>

              <div className="vc-list-card">
                <div className="vc-list-head">
                  <div className="vc-seg">
                    <button
                      type="button"
                      className={`vc-seg-btn ${pulseTab === "inventory" ? "active" : ""}`}
                      onClick={() => setPulseTab("inventory")}
                    >
                      <Boxes size={13} /> Live Stock ({products.length})
                    </button>
                    <button
                      type="button"
                      className={`vc-seg-btn ${pulseTab === "udhaar" ? "active" : ""}`}
                      onClick={() => setPulseTab("udhaar")}
                    >
                      <Users size={13} /> Udhaar ({customers.length})
                    </button>
                    <button
                      type="button"
                      className={`vc-seg-btn ${pulseTab === "suppliers" ? "active" : ""}`}
                      onClick={() => setPulseTab("suppliers")}
                    >
                      <Store size={13} /> Suppliers ({suppliers.length})
                    </button>
                  </div>
                </div>

                {pulseTab === "inventory" ? (
                  <div className="vc-list-items">
                    {products.map((p) => {
                      const isLow = Number(p.stock) <= Number(p.min_stock);
                      return (
                        <div key={p.id} className={`vc-list-row ${isLow ? "low" : ""}`}>
                          <div>
                            <strong>{p.name}</strong>
                            <div style={{ fontSize: 11, color: "#738078" }}>{rupees(p.selling_price)} / {p.unit}</div>
                          </div>
                          <span className={`vc-pill-sm ${isLow ? "warn" : ""}`}>
                            {Number(p.stock)} {p.unit}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ) : pulseTab === "udhaar" ? (
                  <div className="vc-list-items">
                    {customers.map((c) => {
                      const due = Number(c.balance) > 0;
                      return (
                        <div key={c.id} className={`vc-list-row ${due ? "low" : ""}`}>
                          <div>
                            <strong>{c.name}</strong>
                            {c.phone && <div style={{ fontSize: 11, color: "#738078" }}>{c.phone}</div>}
                          </div>
                          <span className={`vc-pill-sm ${due ? "warn" : ""}`}>
                            {due ? `${rupees(c.balance)} due` : "Settled"}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <div className="vc-list-items">
                    {suppliers.map((s) => {
                      const payable = Number(s.balance) > 0;
                      return (
                        <div key={s.id} className={`vc-list-row ${payable ? "low" : ""}`}>
                          <div>
                            <strong>{s.name}</strong>
                            {s.phone && <div style={{ fontSize: 11, color: "#738078" }}>{s.phone}</div>}
                          </div>
                          <span className={`vc-pill-sm ${payable ? "warn" : ""}`}>
                            {payable ? `${rupees(s.balance)} payable` : "Settled"}
                          </span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </aside>
          </div>
        )}
      </main>
    </div>
  );
}
