import { useState } from "react";
import {
  CheckCircle2,
  Database,
  Search,
  ShieldCheck,
} from "lucide-react";
import { RecoveryTimeline } from "../components/RecoveryTimeline";
import { useAuth } from "../context/AuthContext";
import type { ActionIntentResponse } from "../types/api";

interface VerifiedScenarioEvidence {
  id: string;
  title: string;
  faultOrCondition: string;
  expectedInvariant: string;
  verifiedEvidence: string;
  sourceSuite: string;
}

const VERIFIED_EVIDENCE: VerifiedScenarioEvidence[] = [
  {
    id: "normal",
    title: "1. Normal Verified Booking",
    faultOrCondition: "No fault injected (TX0 -> TX1 -> TX2)",
    expectedInvariant:
      "Slot locked FOR UPDATE, Appointment inserted, read-back verified before booking reference is spoken or shown.",
    verifiedEvidence:
      "Verified Ref CL-5FD6BEC6 (Dr. Ananya Deshmukh (Synthetic), 2026-12-10 09:30 IST, status=CONFIRMED) in isolated schema careloop_demo_p6.",
    sourceSuite: "tests/test_phase3_api.py · scripts/demo_phase6_voice.ps1",
  },
  {
    id: "concurrent",
    title: "2. Concurrent Booking Protection",
    faultOrCondition: "Two parallel threads race for identical slot / conversation turn",
    expectedInvariant:
      "PostgreSQL FOR UPDATE row lock + slot unique index guarantee exactly 1 CONFIRMED appointment; loser receives HTTP 409.",
    verifiedEvidence:
      "Concurrent barrier test returned sorted HTTP codes [200, 409] with exactly 1 CONFIRMED appointment in PostgreSQL.",
    sourceSuite: "tests/test_phase3_api.py · tests/test_phase5_conversations.py",
  },
  {
    id: "post_commit",
    title: "3. Post-Commit Confirmation Failure",
    faultOrCondition: "X-CareLoop-Fault: AFTER_COMMIT_BEFORE_READBACK (dev/test only)",
    expectedInvariant:
      "Booking committed in DB, response interrupted -> HTTP 503 UNKNOWN_TRANSACTION_OUTCOME / conversation PENDING_VERIFICATION; no duplicate created.",
    verifiedEvidence:
      "Returned PENDING_VERIFICATION (Action ID e5db39e9-3d49-4f29-9428-3d615bf02b3d) with spoken pending-verification WAV instead of false confirmation.",
    sourceSuite: "tests/test_phase4_recovery.py · scripts/demo_phase6_voice.ps1",
  },
  {
    id: "auto_recovery",
    title: "4. Automatic Recovery of Original Booking",
    faultOrCondition: "PostgreSQL RecoveryWorker (SKIP LOCKED + monotonic attempt fencing)",
    expectedInvariant:
      "Worker inspects DB evidence, finds committed appointment, marks VERIFIED_COMMITTED, and exposes original booking reference.",
    verifiedEvidence:
      "Reconciled original booking CL-54B3ECFC (Dr. Aarav Kulkarni (Synthetic)) and CL-CB0641C7 with 0 duplicate rows; stale worker rejected via STALE_WORKER_REJECTED.",
    sourceSuite: "tests/test_phase4_recovery.py · scripts/demo_phase4_recovery.ps1",
  },
  {
    id: "permanent_handoff",
    title: "5. Permanent Failure Escalated to Staff Owner",
    faultOrCondition: "BEFORE_COMMIT + PERMANENT_RECOVERY_FAILURE",
    expectedInvariant:
      "Retry budget stops cleanly -> ESCALATED_TO_HANDOFF -> HandoffTask assigned to active staff owner with acknowledged_at = null.",
    verifiedEvidence:
      "Created HandoffTask in SUPERVISOR_RECOVERY_QUEUE (status=ASSIGNED, acknowledged_at=null) and verified overdue escalation to SUPERVISOR.",
    sourceSuite: "tests/test_phase4_recovery.py · tests/test_phase7_rag_and_handoffs.py",
  },
];

export function ReliabilityLabPage() {
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();
  const [actionIdInput, setActionIdInput] = useState("");
  const [liveAction, setLiveAction] = useState<ActionIntentResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleLookupAction = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    if (!actionIdInput.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await client.getActionStatus(actionIdInput.trim());
      setLiveAction(res);
    } catch (err) {
      setLiveAction(null);
      setErrorMsg(handleApiError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container" style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: "1.25rem", flexWrap: "wrap" }}>
          <div>
            <div className="cl-eyebrow">TECHNICAL VERIFICATION</div>
            <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF", marginBottom: "0.55rem" }}>
              Reliability Lab.
            </h1>
            <p style={{ margin: 0, maxWidth: "42rem", fontSize: "1.02rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
              Live ActionIntent Recovery Ledger inspector paired with verified isolated-schema execution evidence.
            </p>
          </div>
          <span className="badge badge-blue-dark">
            <ShieldCheck size={14} /> Safe Mode: No Faults Injected Against Public Seed
          </span>
        </div>
      </section>

      <section className="cl-section-offwhite cl-page-shell">
        <div className="cl-container">
      {/* Live ActionIntent Inspector */}
      <div className="cl-card" style={{ marginBottom: "1.5rem" }}>
        <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.65rem" }}>
          <Database size={17} color="#4355E9" />
          <strong>Live ActionIntent &amp; Recovery Timeline Inspector</strong>
        </div>
        <p style={{ margin: "0 0 0.75rem", fontSize: "0.86rem", color: "#475467" }}>
          Inspect any live <span className="mono">action_intent_id</span> from your authenticated session to view real PostgreSQL <span className="mono">TX0 → TX1 → TX2 → Recovery → Handoff</span> state.
        </p>

        <form onSubmit={handleLookupAction} style={{ display: "flex", gap: "0.65rem", flexWrap: "wrap" }}>
          <input
            type="text"
            className="cl-input mono"
            style={{ flex: 1, minWidth: "240px" }}
            placeholder="Paste ActionIntent UUID..."
            value={actionIdInput}
            onChange={(e) => setActionIdInput(e.target.value)}
          />
          <button type="submit" className="btn btn-primary" disabled={busy}>
            <Search size={15} /> {busy ? "Querying..." : "Inspect Live Ledger"}
          </button>
        </form>

        {errorMsg && (
          <div className="badge badge-urgent" style={{ marginTop: "0.75rem", padding: "0.5rem 0.75rem", borderRadius: "8px" }}>
            {errorMsg}
          </div>
        )}

        {liveAction && (
          <div style={{ marginTop: "1rem", paddingTop: "1rem", borderTop: "1px solid #e6ecf2" }}>
            <RecoveryTimeline action={liveAction} />
          </div>
        )}
      </div>

      {/* Clearly Labelled Verified Isolated-Schema Evidence */}
      <div style={{ marginBottom: "0.75rem", display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
        <h2 style={{ margin: 0, fontSize: "1.12rem" }}>
          Verified Isolated-Schema Reliability Scenarios
        </h2>
        <span className="badge badge-neutral">
          Previously Verified Test Evidence (Not Simulated)
        </span>
      </div>

      <div style={{ display: "grid", gap: "0.9rem" }}>
        {VERIFIED_EVIDENCE.map((sc) => (
          <div key={sc.id} className="cl-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.45rem" }}>
              <strong style={{ display: "flex", alignItems: "center", gap: "0.4rem", fontSize: "0.97rem" }}>
                <CheckCircle2 size={16} color="#15803D" /> {sc.title}
              </strong>
              <span className="badge badge-verified mono">{sc.sourceSuite}</span>
            </div>
            <div style={{ display: "grid", gap: "0.3rem", fontSize: "0.86rem", color: "#475467" }}>
              <div>
                <strong>Condition / Fault:</strong>{" "}
                <span className="mono">{sc.faultOrCondition}</span>
              </div>
              <div>
                <strong>Safety Invariant:</strong> {sc.expectedInvariant}
              </div>
              <div style={{ background: "#EEF7F1", border: "1px solid #BBF7D0", color: "#15803D", padding: "0.5rem 0.75rem", borderRadius: "8px", marginTop: "0.25rem" }}>
                <strong>Observed Proof:</strong> {sc.verifiedEvidence}
              </div>
            </div>
          </div>
        ))}
      </div>
        </div>
      </section>
    </div>
  );
}
