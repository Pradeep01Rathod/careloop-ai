import { Link } from "react-router-dom";
import { ArrowRight, CheckCircle2, Database, Layers, Mic, ShieldAlert } from "lucide-react";

const STAGES = [
  {
    step: "01 · LISTEN",
    title: "Turn-based Speech Capture & Validation",
    detail:
      "Browser microphone audio is recorded cleanly as WAV, validated for size, duration, and MIME format, and sent to Smallest.ai Pulse STT in English, Kannada, or Hindi.",
  },
  {
    step: "02 · SAFETY SCREEN",
    title: "Clinical Safety Gateway Always Runs First",
    detail:
      "Before GPT-5 Nano or hospital knowledge retrieval runs, red-flag symptom checks screen the transcript. Urgent complaints immediately halt scheduling and emit emergency instructions (call 112 / go to casualty desk) plus an EMERGENCY_TRIAGE_QUEUE handoff.",
  },
  {
    step: "03 · ACT (TX0 → TX1)",
    title: "Durable Intent & Row-Locked Hospital Mutation",
    detail:
      "Every appointment booking, reschedule, or cancellation first writes a durable TX0 ActionIntent keyed by idempotency_key. TX1 acquires a PostgreSQL FOR UPDATE slot row lock so concurrent callers can never double-book a doctor slot.",
  },
  {
    step: "04 · VERIFY (TX2)",
    title: "Separate Fresh-Transaction Proof Read-Back",
    detail:
      "TX2 opens a fresh read-only transaction to confirm the persisted appointment row and booking reference. CareLoop never speaks or displays success unless TX2 proves VERIFIED_COMMITTED.",
  },
  {
    step: "05 · RECOVER OR HAND OFF",
    title: "Fenced Reconciliation & Accountable Staff Ownership",
    detail:
      "If confirmation is interrupted after commit, RecoveryWorker reconciles the original outcome via SKIP LOCKED without duplicating the booking. If recovery exhausts or urgency triggers, a HandoffTask is assigned to an active coordinator with a hard SLA deadline.",
  },
];

export function HowItWorksPage() {
  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">SYSTEM EXECUTION</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF", maxWidth: "46rem" }}>
            How CareLoop turns ambiguous patient voice calls into verified hospital state.
          </h1>
          <p style={{ maxWidth: "42rem", fontSize: "1.05rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            Listen, Understand, Act, Verify, Complete—without optimistic confirmations or silent failures.
          </p>
        </div>
      </section>

      <section className="cl-section-light">
        <div className="cl-container">
          <div className="cl-editorial-split" style={{ marginBottom: "3.5rem" }}>
            <div style={{ display: "grid", gap: "1rem" }}>
              {STAGES.map((item) => (
                <div key={item.step} className="cl-card">
                  <div className="mono" style={{ fontSize: "0.76rem", fontWeight: 600, color: "var(--royal-blue)", marginBottom: "0.35rem" }}>
                    {item.step}
                  </div>
                  <h2 style={{ margin: "0 0 0.4rem", fontSize: "1.12rem" }}>{item.title}</h2>
                  <p style={{ margin: 0, fontSize: "0.9rem", lineHeight: 1.6, color: "var(--text-slate)" }}>
                    {item.detail}
                  </p>
                </div>
              ))}
            </div>

            <div style={{ display: "grid", gap: "1.5rem" }}>
              <div className="cl-photo-frame">
                <img
                  src="/images/hospital-reception.webp"
                  alt="Modern Indian hospital reception hall"
                />
              </div>
              <div className="cl-card" style={{ background: "var(--off-white)" }}>
                <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.6rem" }}>
                  <ShieldAlert size={18} color="#DC2626" />
                  <strong>Priority Order Guarantee</strong>
                </div>
                <p style={{ margin: "0 0 1rem", fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.6 }}>
                  Safety rules override booking flows and policy answers. Even when a user
                  interrupts mid-TTS playback, interrupted audio cannot cause TX1 to execute twice.
                </p>
                <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
                  <Link to="/receptionist" className="btn btn-primary btn-sm">
                    <Mic size={15} /> Try Voice Pipeline
                  </Link>
                  <Link to="/ledger" className="btn btn-secondary btn-sm">
                    <Database size={15} /> Inspect TX0–TX2 Ledger
                  </Link>
                  <Link to="/lab" className="btn btn-secondary btn-sm">
                    <Layers size={15} /> Fault Scenarios <ArrowRight size={14} />
                  </Link>
                </div>
              </div>
              <div className="cl-card" style={{ display: "flex", gap: "0.65rem", alignItems: "center" }}>
                <CheckCircle2 size={18} color="#15803D" style={{ flexShrink: 0 }} />
                <span style={{ fontSize: "0.86rem", color: "var(--text-slate)" }}>
                  Turn-based Smallest.ai Pulse STT and Lightning v3.1 Pro TTS tested in English, Kannada, and Hindi.
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
