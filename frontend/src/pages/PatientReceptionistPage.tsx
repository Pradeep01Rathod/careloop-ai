import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  KeyRound,
  Mic,
  MicOff,
  Send,
  Square,
  Volume2,
  VolumeX,
} from "lucide-react";
import { AppointmentStatusCard } from "../components/AppointmentStatusCard";
import { useAuth } from "../context/AuthContext";
import type {
  ActionIntentResponse,
  KnowledgeSourceRef,
  PendingConfirmationView,
  VoiceLanguage,
  VoiceLatencyTelemetry,
} from "../types/api";
import { base64WavToObjectUrl, BrowserWavRecorder } from "../utils/wavRecorder";

interface ChatTurn {
  id: string;
  role: "patient" | "assistant";
  text: string;
  state?: string;
  urgent?: boolean;
  sources?: KnowledgeSourceRef[];
}

type ProgressStage =
  | "idle"
  | "listening"
  | "processing_voice"
  | "processing_text"
  | "speaking";

const PROGRESS_LABELS: Record<ProgressStage, string> = {
  idle: "Ready for voice or text turn (turn-based STT)",
  listening: "Listening via browser microphone...",
  processing_voice:
    "Transcribing audio, checking clinical safety, consulting controller & preparing audio...",
  processing_text: "Checking clinical safety, controller & verified hospital data...",
  speaking: "Playing verified voice response...",
};

const JOURNEY_STEPS = [
  { key: "GREETING", label: "Start" },
  { key: "IDENTITY_VERIFICATION", label: "Identity / Dept" },
  { key: "DOCTOR_SELECTION", label: "Doctor & Slot" },
  { key: "AWAITING_CONFIRMATION", label: "Confirm" },
  { key: "VERIFIED_COMPLETION", label: "Verified" },
];

function stepIndexForState(state: string): number {
  if (state === "GREETING" || state === "INTENT_DISCOVERY") return 0;
  if (
    state === "IDENTITY_VERIFICATION" ||
    state === "PATIENT_REGISTRATION" ||
    state === "DEPARTMENT_SELECTION"
  ) {
    return 1;
  }
  if (state === "DOCTOR_SELECTION" || state === "SLOT_SELECTION") return 2;
  if (
    state === "AWAITING_CONFIRMATION" ||
    state === "EXECUTING_ACTION" ||
    state === "PENDING_VERIFICATION" ||
    state === "RECOVERY_IN_PROGRESS"
  ) {
    return 3;
  }
  if (state === "VERIFIED_COMPLETION") return 4;
  return 0;
}

export function PatientReceptionistPage() {
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();

  const [language, setLanguage] = useState<VoiceLanguage>("en");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [currentState, setCurrentState] = useState<string>("GREETING");
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [textInput, setTextInput] = useState("");
  const [stage, setStage] = useState<ProgressStage>("idle");
  const [bars, setBars] = useState<number[]>(() => Array(12).fill(8));
  const [micDeniedMsg, setMicDeniedMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [pendingConfirmation, setPendingConfirmation] =
    useState<PendingConfirmationView | null>(null);
  const [verifiedActionResult, setVerifiedActionResult] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [recoveryStatus, setRecoveryStatus] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [handoffStatus, setHandoffStatus] = useState<Record<
    string,
    unknown
  > | null>(null);
  const [knowledgeSources, setKnowledgeSources] = useState<KnowledgeSourceRef[]>(
    []
  );
  const [polledAction, setPolledAction] = useState<ActionIntentResponse | null>(
    null
  );
  const [telemetry, setTelemetry] = useState<VoiceLatencyTelemetry | null>(null);
  const [lastAudioUrl, setLastAudioUrl] = useState<string | null>(null);

  const recorderRef = useRef<BrowserWavRecorder | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const pendingMsgIdRef = useRef<string | null>(null);

  useEffect(() => {
    return () => {
      if (lastAudioUrl) URL.revokeObjectURL(lastAudioUrl);
      if (audioRef.current) audioRef.current.pause();
    };
  }, [lastAudioUrl]);

  const stopAudioPlayback = async (notifyServer = true) => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      audioRef.current = null;
    }
    if (stage === "speaking") {
      setStage("idle");
    }
    if (notifyServer && conversationId && session) {
      try {
        await client.interruptVoice(conversationId, "patient_stopped_playback");
      } catch {
        // Best-effort server generation fence
      }
    }
  };

  const playWavBase64 = (b64: string | null) => {
    if (!b64) return;
    if (audioRef.current) {
      audioRef.current.pause();
    }
    if (lastAudioUrl) {
      URL.revokeObjectURL(lastAudioUrl);
    }
    const url = base64WavToObjectUrl(b64);
    setLastAudioUrl(url);
    const audio = new Audio(url);
    audioRef.current = audio;
    setStage("speaking");
    audio.onended = () => setStage("idle");
    audio.onerror = () => setStage("idle");
    audio.play().catch(() => {
      // Browser autoplay restriction: keep Play button available
      setStage("idle");
    });
  };

  const startNewSession = async () => {
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    setErrorMsg(null);
    setStage("processing_voice");
    try {
      const res = await client.startVoiceConversation({
        language,
        synthesize_greeting: true,
      });
      setConversationId(res.conversation_id);
      setCurrentState(res.current_state);
      setPendingConfirmation(res.conversation?.pending_confirmation ?? null);
      setVerifiedActionResult(res.verified_action_result);
      setRecoveryStatus(res.recovery_status);
      setHandoffStatus(res.handoff_status);
      setKnowledgeSources(res.knowledge_sources ?? []);
      setTelemetry(res.voice_telemetry);
      setPolledAction(null);
      setTurns([
        {
          id: `start-${Date.now()}`,
          role: "assistant",
          text: res.assistant_response,
          state: res.current_state,
        },
      ]);
      if (res.audio_base64) {
        playWavBase64(res.audio_base64);
      } else {
        setStage("idle");
      }
    } catch (err) {
      setStage("idle");
      setErrorMsg(handleApiError(err));
    }
  };

  const ensureConversation = async (): Promise<string> => {
    if (conversationId) return conversationId;
    const res = await client.startVoiceConversation({
      language,
      synthesize_greeting: false,
    });
    setConversationId(res.conversation_id);
    setCurrentState(res.current_state);
    return res.conversation_id;
  };

  const handleToggleRecording = async () => {
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    setErrorMsg(null);
    setMicDeniedMsg(null);

    if (stage === "listening" && recorderRef.current) {
      setStage("processing_voice");
      setBars(Array(12).fill(8));
      try {
        const rec = await recorderRef.current.stop();
        recorderRef.current = null;
        if (rec.durationSeconds < 0.15) {
          setStage("idle");
          setErrorMsg("Recording was too short. Please hold/speak clearly or use text input.");
          return;
        }
        const cid = await ensureConversation();
        const msgId = `voice-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
        const turn = await client.sendVoiceTurn(cid, rec.wavBlob, {
          language,
          messageId: msgId,
          contentType: "audio/wav",
        });
        setCurrentState(turn.current_state);
        setPendingConfirmation(turn.conversation?.pending_confirmation ?? null);
        setVerifiedActionResult(turn.verified_action_result);
        setRecoveryStatus(turn.recovery_status);
        setHandoffStatus(turn.handoff_status);
        setKnowledgeSources(turn.knowledge_sources ?? []);
        setTelemetry(turn.voice_telemetry);
        setTurns((prev) => [
          ...prev,
          ...(turn.transcript
            ? [{ id: `${msgId}-p`, role: "patient" as const, text: turn.transcript }]
            : []),
          {
            id: `${msgId}-a`,
            role: "assistant" as const,
            text: turn.assistant_response,
            state: turn.current_state,
            urgent: turn.current_state === "URGENT_ESCALATION",
            sources: turn.knowledge_sources,
          },
        ]);
        if (turn.audio_base64 && !turn.interrupted) {
          playWavBase64(turn.audio_base64);
        } else {
          setStage("idle");
        }
      } catch (err) {
        setStage("idle");
        setErrorMsg(handleApiError(err));
      }
      return;
    }

    if (stage === "speaking") {
      await stopAudioPlayback(true);
    }

    try {
      const rec = new BrowserWavRecorder();
      recorderRef.current = rec;
      await rec.start((levels) => setBars(levels));
      setStage("listening");
    } catch (err) {
      recorderRef.current = null;
      setStage("idle");
      setMicDeniedMsg(
        err instanceof Error
          ? `${err.message} You can continue using text input below.`
          : "Microphone permission denied. Please continue using text input below."
      );
    }
  };

  const sendTextMessage = async (rawMessage: string) => {
    const trimmed = rawMessage.trim();
    if (!trimmed) return;
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    if (stage === "speaking") {
      await stopAudioPlayback(true);
    }

    setErrorMsg(null);
    setStage("processing_text");
    const msgId =
      pendingMsgIdRef.current ??
      `txt-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
    pendingMsgIdRef.current = msgId;

    try {
      const cid = await ensureConversation();
      const resp = await client.sendMessage(cid, {
        message: trimmed,
        message_id: msgId,
      });
      pendingMsgIdRef.current = null;
      setTextInput("");
      setCurrentState(resp.current_state);
      setPendingConfirmation(resp.pending_confirmation);
      setVerifiedActionResult(resp.verified_action_result);
      setRecoveryStatus(resp.recovery_status);
      setHandoffStatus(resp.handoff_status);
      setKnowledgeSources(resp.knowledge_sources ?? []);
      setTurns((prev) => [
        ...prev,
        { id: `${msgId}-p`, role: "patient", text: trimmed },
        {
          id: `${msgId}-a`,
          role: "assistant",
          text: resp.assistant_response,
          state: resp.current_state,
          urgent: resp.current_state === "URGENT_ESCALATION",
          sources: resp.knowledge_sources,
        },
      ]);
      setStage("idle");
    } catch (err) {
      setStage("idle");
      setErrorMsg(handleApiError(err));
    }
  };

  const handleRefreshRecovery = async (actionId: string) => {
    setErrorMsg(null);
    try {
      const act = await client.getActionStatus(actionId);
      setPolledAction(act);
      if (conversationId) {
        const status = await client.getConversationStatus(conversationId);
        setCurrentState(status.current_state);
        setVerifiedActionResult(status.verified_action_result);
        setRecoveryStatus(status.recovery_status);
      }
    } catch (err) {
      setErrorMsg(handleApiError(err));
    }
  };

  const busy = stage === "processing_voice" || stage === "processing_text";
  const activeStep = stepIndexForState(currentState);

  return (
    <div>
      <section className="cl-dark-header" style={{ paddingBottom: "2.25rem" }}>
        <div className="cl-container" style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: "1rem", flexWrap: "wrap" }}>
          <div>
            <div className="cl-eyebrow">MULTILINGUAL VOICE &amp; TEXT RECEPTION</div>
            <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF", marginBottom: "0.45rem" }}>
              AI Patient Receptionist.
            </h1>
            <p style={{ margin: 0, color: "var(--text-secondary-dark)", fontSize: "0.96rem", maxWidth: "42rem" }}>
              Turn-based speech recognition and WAV audio synthesis in English, Kannada, and Hindi, paired with clinical safety screening and verified database commits.
            </p>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", flexWrap: "wrap" }}>
            <label style={{ fontSize: "0.82rem", fontWeight: 600, display: "flex", alignItems: "center", gap: "0.45rem", color: "#BFC5D1" }}>
              Language:
              <select
                aria-label="Conversation language"
                className="cl-input"
                style={{ width: "auto", padding: "0.45rem 0.75rem", background: "#202531", color: "#FFFFFF", borderColor: "rgba(248,250,252,0.2)" }}
                value={language}
                disabled={Boolean(conversationId) || busy}
                onChange={(e) => setLanguage(e.target.value as VoiceLanguage)}
              >
                <option value="en">English (en)</option>
                <option value="kn">Kannada (kn)</option>
                <option value="hi">Hindi (hi)</option>
              </select>
            </label>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={startNewSession}
              disabled={busy || stage === "listening"}
            >
              {conversationId ? "New Voice Session" : "Start Voice Session"}
            </button>
          </div>
        </div>
      </section>

      <section className="cl-section-offwhite cl-page-shell" style={{ paddingTop: "1.8rem" }}>
        <div className="cl-container">
      {!session && (
        <div
          className="cl-card"
          style={{
            marginBottom: "1.2rem",
            background: "#FFFFFF",
            borderColor: "#4355E9",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "1rem",
            flexWrap: "wrap",
          }}
        >
          <div style={{ fontSize: "0.88rem", color: "#475467" }}>
            <strong style={{ color: "#101828" }}>Authentication Required:</strong> Sign in with a synthetic patient or receptionist session to start a voice conversation.
          </div>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={() => setAuthModalOpen(true)}
          >
            <KeyRound size={15} /> Sign In
          </button>
        </div>
      )}

      {/* Journey Progress Bar */}
      <div className="cl-card" style={{ marginBottom: "1.25rem", padding: "1rem 1.25rem" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.65rem", flexWrap: "wrap", gap: "0.5rem" }}>
          <span style={{ fontSize: "0.82rem", fontWeight: 600, color: "#475467" }}>
            Patient Journey Progress
          </span>
          <span className="badge badge-blue mono">State: {currentState}</span>
        </div>
        <div className="journey-bar">
          {JOURNEY_STEPS.map((st, idx) => {
            const done = idx < activeStep || (idx === 4 && currentState === "VERIFIED_COMPLETION");
            const active = idx === activeStep && currentState !== "VERIFIED_COMPLETION";
            return (
              <div
                key={st.key}
                className={`journey-step ${done ? "done" : active ? "active" : ""}`}
                style={{ textAlign: "center" }}
              >
                {st.label}
              </div>
            );
          })}
        </div>
      </div>

      <div className="grid-2col-main">
        {/* Left: Dark Graphite Voice Interaction Area + Crisp Light Conversation Transcript */}
        <div className="cl-card" style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
          <div
            className="voice-panel-dark"
            style={{
              padding: "1.1rem 1.25rem",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: "1rem",
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: "0.95rem" }}>
              <button
                type="button"
                className={`btn ${stage === "listening" ? "btn-danger" : "btn-primary"}`}
                onClick={handleToggleRecording}
                disabled={busy}
                aria-label={stage === "listening" ? "Stop recording and send" : "Start voice recording"}
              >
                {stage === "listening" ? (
                  <>
                    <Square size={16} /> Stop &amp; Send
                  </>
                ) : (
                  <>
                    <Mic size={16} /> Speak
                  </>
                )}
              </button>

              <div className="waveform" aria-hidden="true">
                {bars.map((h, i) => (
                  <span
                    key={i}
                    className="waveform-bar"
                    style={{
                      height: `${stage === "listening" ? h : stage === "speaking" ? 10 + ((i * 7) % 24) : 8}px`,
                      opacity: stage === "listening" || stage === "speaking" ? 1 : 0.4,
                    }}
                  />
                ))}
              </div>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
              {lastAudioUrl && stage !== "speaking" && (
                <button
                  type="button"
                  className="btn btn-outline-dark btn-sm"
                  onClick={() => {
                    const a = new Audio(lastAudioUrl);
                    audioRef.current = a;
                    setStage("speaking");
                    a.onended = () => setStage("idle");
                    a.play().catch(() => setStage("idle"));
                  }}
                >
                  <Volume2 size={15} /> Replay Audio
                </button>
              )}
              {stage === "speaking" && (
                <button
                  type="button"
                  className="btn btn-danger btn-sm"
                  onClick={() => stopAudioPlayback(true)}
                >
                  <VolumeX size={15} /> Stop Speaking
                </button>
              )}
            </div>
          </div>

          {/* Truthful Progress Label */}
          <div style={{ fontSize: "0.82rem", color: "#475467", display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
            <span>{PROGRESS_LABELS[stage]}</span>
            {conversationId && (
              <span className="mono" style={{ fontSize: "0.74rem" }}>
                ID: {conversationId.slice(0, 8)}
              </span>
            )}
          </div>

          {micDeniedMsg && (
            <div
              className="badge badge-pending"
              style={{ borderRadius: "10px", padding: "0.6rem 0.85rem", justifyContent: "flex-start" }}
            >
              <MicOff size={15} /> {micDeniedMsg}
            </div>
          )}

          {errorMsg && (
            <div
              className="badge badge-urgent"
              style={{ borderRadius: "10px", padding: "0.6rem 0.85rem", justifyContent: "flex-start" }}
            >
              <AlertCircle size={15} /> {errorMsg}
            </div>
          )}

          {/* Transcript */}
          <div className="transcript-box" aria-live="polite">
            {turns.length === 0 ? (
              <div style={{ color: "#475467", fontSize: "0.9rem", padding: "2rem 0.75rem", textAlign: "center" }}>
                Click <strong>Start Voice Session</strong>, press <strong>Speak</strong>, or enter a request below (for example: &ldquo;I want to book a Cardiology appointment&rdquo; or &ldquo;What are the ICU visiting hours?&rdquo;).
              </div>
            ) : (
              turns.map((t) => (
                <div
                  key={t.id}
                  className={`bubble ${
                    t.role === "patient"
                      ? "bubble-patient"
                      : t.urgent
                      ? "bubble-urgent"
                      : "bubble-assistant"
                  }`}
                >
                  <div style={{ fontSize: "0.7rem", opacity: 0.78, marginBottom: "0.2rem", fontWeight: 600 }}>
                    {t.role === "patient" ? "Patient" : "CareLoop Receptionist"}
                  </div>
                  <div style={{ whiteSpace: "pre-wrap" }}>{t.text}</div>
                </div>
              ))
            )}
          </div>

          {/* Text Input Fallback */}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              sendTextMessage(textInput);
            }}
            style={{ display: "flex", gap: "0.55rem" }}
          >
            <input
              type="text"
              className="cl-input"
              style={{ flex: 1 }}
              placeholder="Text input fallback (appointments, policy questions, or 'speak to staff')..."
              value={textInput}
              disabled={busy || stage === "listening"}
              onChange={(e) => setTextInput(e.target.value)}
            />
            <button
              type="submit"
              className="btn btn-primary"
              disabled={busy || stage === "listening" || !textInput.trim()}
            >
              <Send size={15} /> Send
            </button>
          </form>

          {/* Voice Latency Telemetry */}
          {telemetry && (
            <div
              className="mono"
              style={{
                fontSize: "0.74rem",
                color: "#475467",
                display: "flex",
                gap: "0.9rem",
                flexWrap: "wrap",
                borderTop: "1px solid #DCE2EE",
                paddingTop: "0.75rem",
              }}
            >
              <span>STT: {telemetry.stt_latency_ms}ms</span>
              <span>GPT-5 Nano: {telemetry.ai_latency_ms}ms</span>
              <span>DB Tools: {telemetry.tool_latency_ms}ms</span>
              <span>TTS ({telemetry.voice_id}): {telemetry.tts_latency_ms}ms</span>
              <span>E2E: {telemetry.end_to_end_latency_ms}ms</span>
            </div>
          )}
        </div>

        {/* Right: Appointment Confirmation, Pending Recovery & Knowledge Sources */}
        <AppointmentStatusCard
          currentState={currentState}
          pendingConfirmation={pendingConfirmation}
          verifiedActionResult={verifiedActionResult}
          recoveryStatus={recoveryStatus}
          handoffStatus={handoffStatus}
          knowledgeSources={knowledgeSources}
          polledAction={polledAction}
          onConfirmAction={() => sendTextMessage("yes")}
          onChangeAction={() => sendTextMessage("Actually change the slot")}
          onRefreshRecovery={handleRefreshRecovery}
          busy={busy}
        />
      </div>
        </div>
      </section>
    </div>
  );
}
