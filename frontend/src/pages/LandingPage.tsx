import { useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  ArrowUpRight,
  CheckCircle2,
  FlaskConical,
  Layers,
  Mic,
  Play,
  ShieldCheck,
  Users,
} from "lucide-react";

const WORKFLOW_STAGES = [
  {
    code: "01",
    title: "Listen",
    summary: "Turn-based Smallest.ai Pulse speech recognition captures patient audio in English, Kannada, or Hindi with explicit size and timeout bounds.",
  },
  {
    code: "02",
    title: "Understand",
    summary: "Clinical Safety Gateway screens every turn first for urgent red-flag symptoms before GPT-5 Nano or hospital knowledge RAG runs.",
  },
  {
    code: "03",
    title: "Act",
    summary: "Authorized requests acquire PostgreSQL row locks (FOR UPDATE) and write a durable TX0 intent keyed for idempotent execution.",
  },
  {
    code: "04",
    title: "Verify",
    summary: "TX2 opens a fresh read-back transaction. Booking confirmation is spoken or shown only after verified database commit.",
  },
  {
    code: "05",
    title: "Complete",
    summary: "If outcome proof is interrupted, RecoveryWorker reconciles the original intent or escalates with a tracked deadline to a named staff owner.",
  },
];

export function LandingPage() {
  const [parallax, setParallax] = useState({ x: 0, y: 0 });
  const [activeStage, setActiveStage] = useState(0);

  const handleHeroMove = (e: React.MouseEvent<HTMLElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const nx = (e.clientX - rect.left) / rect.width - 0.5;
    const ny = (e.clientY - rect.top) / rect.height - 0.5;
    setParallax({ x: nx * 12, y: ny * 10 });
  };

  return (
    <div>
      {/* HERO — Edge-to-edge graphite & charcoal studio stage */}
      <section
        className="cl-hero"
        onMouseMove={handleHeroMove}
        onMouseLeave={() => setParallax({ x: 0, y: 0 })}
      >
        <div className="cl-container">
          <div className="cl-hero-grid">
            <div className="cl-hero-copy">
              <div className="cl-eyebrow">AUTONOMOUS HOSPITAL RECEPTIONIST</div>
              <h1 className="cl-hero-h1">
                <span className="cl-hero-line">Every conversation.</span>
                <span className="cl-hero-line">Every action.</span>
                <span className="cl-hero-line">Accounted for.</span>
              </h1>
              <p className="cl-hero-desc">
                The AI hospital receptionist that talks, books, verifies and helps recover
                interrupted patient requests.
              </p>
              <div className="cl-hero-actions">
                <Link to="/receptionist" className="btn btn-primary">
                  <span>Talk to CareLoop</span>
                  <ArrowRight size={16} />
                </Link>
                <Link to="/lab" className="btn btn-outline-dark">
                  <Play size={14} fill="currentColor" />
                  <span>Watch Demo</span>
                </Link>
              </div>
              <p
                style={{
                  marginTop: "1.35rem",
                  fontSize: "0.78rem",
                  color: "#8E96A8",
                  letterSpacing: "0.01em",
                }}
              >
                Conceptual voice-interface software representation · Synthetic demonstration hospital NAVACARE-BLR-SYNTH
              </p>
            </div>

            <div className="cl-hero-visual">
              <div className="cl-hero-orbit" aria-hidden="true" />
              <div
                className="cl-hero-device-frame"
                style={{
                  transform: `translate3d(${parallax.x}px, ${parallax.y}px, 0)`,
                }}
              >
                <img
                  src="/images/careloop-voice-hero.webp"
                  alt="CareLoop AI voice receptionist conceptual acoustic disc interface"
                  className="cl-hero-device-img"
                />
                <div className="cl-hero-waveform-overlay" aria-hidden="true">
                  {[10, 18, 12, 24, 15, 22, 11, 19, 13].map((h, i) => (
                    <span
                      key={i}
                      className="cl-hero-waveform-bar"
                      style={{
                        height: `${h}px`,
                        animationDelay: `${i * 110}ms`,
                      }}
                    />
                  ))}
                  <span
                    className="mono"
                    style={{
                      fontSize: "0.68rem",
                      color: "#B8C8FF",
                      marginLeft: "0.45rem",
                      letterSpacing: "0.06em",
                    }}
                  >
                    TX0 · TX1 · TX2 VERIFIED
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* FIRST SECTION BELOW HERO — Three-column off-white strip */}
      <section className="cl-pillars-strip" aria-label="Core reliability guarantees">
        <div className="cl-container">
          <div className="cl-pillars-grid">
            <div className="cl-pillar-col">
              <span className="cl-pillar-icon" aria-hidden="true">
                <ShieldCheck size={20} />
              </span>
              <h2 className="cl-pillar-title">Verified Commit</h2>
              <p className="cl-pillar-desc">
                Evidence-backed hospital actions, confirmed only after backend verification.
              </p>
            </div>

            <div className="cl-pillar-col">
              <span className="cl-pillar-icon" aria-hidden="true">
                <Layers size={20} />
              </span>
              <h2 className="cl-pillar-title">Recovery Ledger</h2>
              <p className="cl-pillar-desc">
                Detects interrupted actions and reconciles their original outcomes.
              </p>
            </div>

            <div className="cl-pillar-col">
              <span className="cl-pillar-icon" aria-hidden="true">
                <Users size={20} />
              </span>
              <h2 className="cl-pillar-title">Human Handoff</h2>
              <p className="cl-pillar-desc">
                Assigned, acknowledged and tracked assistance from hospital staff.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* SECTION A — A more reliable hospital experience */}
      <section className="cl-section-light">
        <div className="cl-container">
          <div className="cl-editorial-split">
            <div>
              <div className="cl-eyebrow cl-eyebrow--light">CLINICAL FRONT-DESK RELIABILITY</div>
              <h2 className="cl-editorial-h2">
                A more reliable hospital experience.
              </h2>
              <p style={{ fontSize: "1.02rem", lineHeight: 1.7, color: "var(--text-slate)", marginBottom: "1.6rem" }}>
                Ordinary hospital reception counters and naive voice bots leave patients
                guessing whether an appointment truly went through, lose urgent symptoms
                inside routine scheduling menus, and drop unanswered requests between shifts.
              </p>
              <div style={{ display: "grid", gap: "0.85rem", marginBottom: "1.75rem" }}>
                {[
                  ["Missed patient requests", "Every intent is durably persisted at TX0 before hospital execution begins."],
                  ["Language barriers", "Tested English, Kannada, and Hindi voice & text reception under a single controller."],
                  ["Uncertain booking outcomes", "Pending verification replaces false promises until PostgreSQL read-back proves commit."],
                  ["Untracked human handoffs", "Escalated tasks carry a named staff owner, SLA deadline, and persistent acknowledgement log."],
                ].map(([title, copy]) => (
                  <div
                    key={title}
                    style={{
                      display: "flex",
                      gap: "0.75rem",
                      alignItems: "flex-start",
                      padding: "0.75rem 0.95rem",
                      borderRadius: "10px",
                      background: "var(--off-white)",
                      border: "1px solid var(--border-light)",
                    }}
                  >
                    <CheckCircle2 size={18} color="#4355E9" style={{ marginTop: "2px", flexShrink: 0 }} />
                    <div>
                      <strong style={{ fontSize: "0.93rem", display: "block" }}>{title}</strong>
                      <span style={{ fontSize: "0.86rem", color: "var(--text-slate)" }}>{copy}</span>
                    </div>
                  </div>
                ))}
              </div>
              <Link to="/about" className="btn btn-secondary">
                Safety & Architecture Principles <ArrowRight size={15} />
              </Link>
            </div>

            <div className="cl-photo-frame">
              <img
                src="/images/hospital-reception.webp"
                alt="Sunlit contemporary Indian hospital reception atrium"
              />
            </div>
          </div>
        </div>
      </section>

      {/* SECTION B — How CareLoop works */}
      <section className="cl-section-offwhite">
        <div className="cl-container">
          <div style={{ maxWidth: "46rem" }}>
            <div className="cl-eyebrow cl-eyebrow--light">EXECUTION PIPELINE</div>
            <h2 className="cl-editorial-h2">How CareLoop works.</h2>
            <p style={{ fontSize: "1rem", lineHeight: 1.65, color: "var(--text-slate)" }}>
              From speech capture to verified hospital state: verification, automated recovery,
              and staff handoff follow the true outcome in PostgreSQL—never optimistic guesses.
            </p>
          </div>

          <div className="cl-workflow-row">
            {WORKFLOW_STAGES.map((st, idx) => (
              <button
                key={st.code}
                type="button"
                className={`cl-workflow-step ${activeStage === idx ? "active" : ""}`}
                onClick={() => setActiveStage(idx)}
                style={{ textAlign: "left", cursor: "pointer" }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.7rem" }}>
                  <span className="mono" style={{ fontSize: "0.76rem", color: "var(--royal-blue)", fontWeight: 600 }}>
                    STEP {st.code}
                  </span>
                  {idx < WORKFLOW_STAGES.length - 1 && (
                    <ArrowRight size={14} color="#8E96A8" aria-hidden="true" />
                  )}
                </div>
                <div style={{ fontFamily: "var(--font-display)", fontSize: "1.18rem", fontWeight: 600, marginBottom: "0.45rem" }}>
                  {st.title}
                </div>
                <p style={{ margin: 0, fontSize: "0.84rem", lineHeight: 1.55, color: "var(--text-slate)" }}>
                  {st.summary}
                </p>
              </button>
            ))}
          </div>

          <div style={{ marginTop: "2rem", display: "flex", gap: "0.85rem", flexWrap: "wrap" }}>
            <Link to="/how-it-works" className="btn btn-primary">
              Explore Full Execution Pipeline <ArrowRight size={15} />
            </Link>
            <Link to="/ledger" className="btn btn-secondary">
              Inspect Recovery Ledger
            </Link>
          </div>
        </div>
      </section>

      {/* SECTION C — Our Three Innovations (Alternating Editorial Bands) */}
      <section className="cl-section-light">
        <div className="cl-container" style={{ display: "grid", gap: "5.5rem" }}>
          {/* Innovation 1: Verified Commit */}
          <div className="cl-editorial-split">
            <div className="cl-photo-frame cl-photo-frame--dark">
              <img
                src="/images/careloop-verified-commit.webp"
                alt="Minimalist architectural shield representing CareLoop Verified Commit"
              />
            </div>
            <div>
              <span className="badge badge-blue">Innovation 01</span>
              <h3 className="cl-editorial-h2" style={{ fontSize: "clamp(1.75rem, 2.8vw, 2.5rem)" }}>
                Verified Commit Engine
              </h3>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                CareLoop never speaks or displays a booking confirmation from memory. Every
                slot reservation locks the PostgreSQL row, writes the appointment in TX1, and
                re-reads it in a separate TX2 verification transaction.
              </p>
              <div className="cl-card" style={{ background: "var(--off-white)", marginTop: "1.2rem" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.45rem" }}>
                  <span className="badge badge-verified">VERIFIED_COMMITTED</span>
                  <span className="mono" style={{ fontSize: "0.76rem", color: "var(--text-slate)" }}>
                    TX2 Fresh Read-Back
                  </span>
                </div>
                <div style={{ fontSize: "0.88rem", color: "var(--text-dark)" }}>
                  Confirmation payload includes real <span className="mono">booking_reference</span> and
                  action audit trail—or enters <span className="mono">PENDING_VERIFICATION</span> if read-back fails.
                </div>
              </div>
            </div>
          </div>

          {/* Innovation 2: Recovery Ledger */}
          <div className="cl-editorial-split">
            <div>
              <span className="badge badge-blue">Innovation 02</span>
              <h3 className="cl-editorial-h2" style={{ fontSize: "clamp(1.75rem, 2.8vw, 2.5rem)" }}>
                Recovery Ledger & Fencing
              </h3>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                When a network interruption strikes after database commit, retrying blindly
                creates duplicate bookings. CareLoop’s PostgreSQL RecoveryWorker claims tasks via{" "}
                <span className="mono">SKIP LOCKED</span>, reconciles existing DB proof, and blocks stale workers.
              </p>
              <div style={{ display: "flex", gap: "0.65rem", flexWrap: "wrap", marginTop: "1.25rem" }}>
                <Link to="/ledger" className="btn btn-secondary">
                  View TX0–TX2 Timeline <ArrowRight size={15} />
                </Link>
                <Link to="/features" className="btn btn-secondary">
                  Compare Core Features
                </Link>
              </div>
            </div>
            <div className="cl-photo-frame cl-photo-frame--dark">
              <img
                src="/images/careloop-recovery-ledger.webp"
                alt="Interlocking metallic bands representing continuous transaction reconciliation"
              />
            </div>
          </div>

          {/* Innovation 3: Accountable Human Handoff */}
          <div className="cl-editorial-split">
            <div className="cl-photo-frame">
              <img
                src="/images/healthcare-coordinator.webp"
                alt="Indian hospital care coordinator reviewing a clinical schedule workstation"
              />
            </div>
            <div>
              <span className="badge badge-blue">Innovation 03</span>
              <h3 className="cl-editorial-h2" style={{ fontSize: "clamp(1.75rem, 2.8vw, 2.5rem)" }}>
                Accountable Human Handoff
              </h3>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                An AI failure or urgent symptom must never silently land in an unmonitored queue.
                CareLoop assigns a specific active hospital coordinator with a hard SLA deadline
                and requires persisted acknowledgement before resolution.
              </p>
              <Link to="/staff" className="btn btn-primary" style={{ marginTop: "1.1rem" }}>
                Open Staff Command Center <ArrowUpRight size={15} />
              </Link>
            </div>
          </div>
        </div>
      </section>

      {/* SECTION D — Multilingual Voice Experience */}
      <section className="cl-section-dark">
        <div className="cl-container">
          <div className="cl-editorial-split">
            <div>
              <div className="cl-eyebrow">MULTILINGUAL VOICE RECEPTION</div>
              <h2 className="cl-editorial-h2" style={{ color: "#FFFFFF" }}>
                English, Kannada, and Hindi.
              </h2>
              <p style={{ fontSize: "1rem", lineHeight: 1.7, color: "var(--text-secondary-dark)" }}>
                Patients select their preferred language once and stay in it through symptom
                screening, hospital policy questions, and appointment selection. CareLoop uses
                turn-based Smallest.ai Pulse STT and Lightning v3.1 Pro TTS audio responses—and
                returns grounded text if voice synthesis times out.
              </p>
              <div style={{ display: "grid", gap: "0.65rem", marginTop: "1.5rem" }}>
                {[
                  ["English (en)", "Verified live booking turn-by-turn & emergency interruption tested."],
                  ["Kannada (kn)", "Verified live Kannada voice turn recognition and spoken WAV synthesis."],
                  ["Hindi (hi)", "Verified live Hindi voice STT/TTS round-trip compatibility."],
                ].map(([lang, desc]) => (
                  <div
                    key={lang}
                    style={{
                      padding: "0.85rem 1rem",
                      borderRadius: "10px",
                      background: "var(--bg-graphite)",
                      border: "1px solid var(--border-dark)",
                    }}
                  >
                    <strong style={{ color: "#FFFFFF", fontSize: "0.92rem" }}>{lang}</strong>
                    <div style={{ fontSize: "0.83rem", color: "var(--text-secondary-dark)", marginTop: "0.2rem" }}>
                      {desc}
                    </div>
                  </div>
                ))}
              </div>
              <div style={{ marginTop: "1.6rem" }}>
                <Link to="/receptionist" className="btn btn-primary">
                  <Mic size={16} /> Try Voice Receptionist
                </Link>
              </div>
            </div>

            <div className="cl-photo-frame cl-photo-frame--dark">
              <img
                src="/images/patient-voice-assistance.webp"
                alt="Patient speaking into a smartphone for hospital reception assistance in natural daylight"
              />
            </div>
          </div>
        </div>
      </section>

      {/* SECTION E — Reliability Demonstration */}
      <section className="cl-section-offwhite">
        <div className="cl-container">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", flexWrap: "wrap", gap: "1rem", marginBottom: "2rem" }}>
            <div>
              <div className="cl-eyebrow cl-eyebrow--light">ISOLATED VERIFICATION EVIDENCE</div>
              <h2 className="cl-editorial-h2" style={{ marginBottom: 0 }}>
                Verified in isolated PostgreSQL schemas.
              </h2>
            </div>
            <Link to="/lab" className="btn btn-primary">
              <FlaskConical size={16} /> Open Reliability Lab
            </Link>
          </div>

          <div className="grid-3col">
            <div className="cl-card">
              <span className="badge badge-verified">Tests 30/30 + 9/9</span>
              <h3 style={{ margin: "0.85rem 0 0.45rem", fontSize: "1.08rem" }}>Concurrent Race Locks</h3>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.55 }}>
                Parallel booking barrier requests produced exact HTTP <span className="mono">[200, 409]</span>{" "}
                outcomes with zero duplicate slot rows.
              </p>
            </div>
            <div className="cl-card">
              <span className="badge badge-pending">Post-Commit Fault</span>
              <h3 style={{ margin: "0.85rem 0 0.45rem", fontSize: "1.08rem" }}>Zero Silent Failures</h3>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.55 }}>
                When read-back fails after commit, CareLoop enters <span className="mono">PENDING_VERIFICATION</span> and recovers the original booking reference cleanly.
              </p>
            </div>
            <div className="cl-card">
              <span className="badge badge-blue">RAG + Safety First</span>
              <h3 style={{ margin: "0.85rem 0 0.45rem", fontSize: "1.08rem" }}>5/5 Knowledge Chunks Indexed</h3>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.55 }}>
                Approved NAVACARE-BLR-SYNTH documents grounded via 1536-dim pgvector retrieval; urgent symptoms always bypass scheduling.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* SECTION F — Final Dark Graphite CTA */}
      <section className="cl-section-dark" style={{ background: "var(--bg-graphite)", borderTop: "1px solid var(--border-dark)" }}>
        <div className="cl-container" style={{ textAlign: "center", maxWidth: "52rem" }}>
          <div className="cl-eyebrow" style={{ justifyContent: "center" }}>START NOW</div>
          <h2 className="cl-editorial-h2" style={{ color: "#FFFFFF", fontSize: "clamp(2.1rem, 4vw, 3.5rem)" }}>
            Healthcare conversations deserve reliable outcomes.
          </h2>
          <p style={{ fontSize: "1.04rem", color: "var(--text-secondary-dark)", marginBottom: "2rem", lineHeight: 1.65 }}>
            Test CareLoop AI using synthetic demonstration credentials (NAVACARE-BLR-SYNTH) across
            patient voice conversations, hospital knowledge queries, and accountable staff operations.
          </p>
          <div style={{ display: "flex", justifyContent: "center", gap: "1rem", flexWrap: "wrap" }}>
            <Link to="/receptionist" className="btn btn-primary">
              Talk to CareLoop <ArrowRight size={16} />
            </Link>
            <Link to="/staff" className="btn btn-outline-dark">
              Staff Portal <ArrowUpRight size={16} />
            </Link>
          </div>
        </div>
      </section>
    </div>
  );
}
