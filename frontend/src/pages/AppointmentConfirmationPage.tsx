import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  AlertCircle,
  CalendarCheck,
  Clock,
  KeyRound,
  RefreshCw,
  Search,
} from "lucide-react";
import { RecoveryTimeline } from "../components/RecoveryTimeline";
import { useAuth } from "../context/AuthContext";
import type { ActionIntentResponse, AppointmentReadResponse } from "../types/api";

export function AppointmentConfirmationPage() {
  const [params, setParams] = useSearchParams();
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();

  const [appointmentIdInput, setAppointmentIdInput] = useState(params.get("id") ?? "");
  const [actionIdInput, setActionIdInput] = useState(params.get("action") ?? "");

  const [appointment, setAppointment] = useState<AppointmentReadResponse | null>(null);
  const [actionIntent, setActionIntent] = useState<ActionIntentResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadConfirmation = async (
    apptId: string,
    actId: string,
    isCancelled?: () => boolean
  ) => {
    if (!session) return;
    if (!apptId && !actId) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const [apptRes, actRes] = await Promise.all([
        apptId ? client.getAppointment(apptId) : Promise.resolve(null),
        actId ? client.getActionStatus(actId) : Promise.resolve(null),
      ]);
      if (isCancelled?.()) return;
      setAppointment(apptRes);
      setActionIntent(actRes);
    } catch (err) {
      if (!isCancelled?.()) {
        setErrorMsg(handleApiError(err));
      }
    } finally {
      if (!isCancelled?.()) {
        setBusy(false);
      }
    }
  };

  useEffect(() => {
    const id = params.get("id") ?? "";
    const act = params.get("action") ?? "";
    setAppointmentIdInput(id);
    setActionIdInput(act);
    if (!session || (!id && !act)) return;
    let cancelled = false;
    loadConfirmation(id, act, () => cancelled);
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.token, params]);

  const handleLookup = (e: React.FormEvent) => {
    e.preventDefault();
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    const next = new URLSearchParams();
    if (appointmentIdInput.trim()) next.set("id", appointmentIdInput.trim());
    if (actionIdInput.trim()) next.set("action", actionIdInput.trim());
    setParams(next);
  };

  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">TX2 VERIFICATION RECORD</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF" }}>
            Appointment Confirmation & Proof.
          </h1>
          <p style={{ maxWidth: "42rem", fontSize: "1.02rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            Booking confirmations render strictly from verified PostgreSQL records. Unconfirmed outcomes surface a pending verification state connected to the Recovery Ledger API.
          </p>
        </div>
      </section>

      <section className="cl-section-offwhite cl-page-shell">
        <div className="cl-container" style={{ display: "grid", gap: "1.5rem" }}>
          {!session && (
            <div className="cl-card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "1rem", borderColor: "var(--royal-blue)" }}>
              <div>
                <strong>Authentication Required</strong>
                <div style={{ fontSize: "0.86rem", color: "var(--text-slate)" }}>
                  Sign in to inspect authorized appointment records and TX2 commit status.
                </div>
              </div>
              <button type="button" className="btn btn-primary btn-sm" onClick={() => setAuthModalOpen(true)}>
                <KeyRound size={14} /> Synthetic Sign-In
              </button>
            </div>
          )}

          <form className="cl-card" onSubmit={handleLookup} style={{ display: "grid", gap: "0.85rem" }}>
            <strong>Verify Appointment or Action Intent</strong>
            <div className="grid-2col">
              <input
                className="cl-input mono"
                placeholder="Appointment UUID"
                value={appointmentIdInput}
                onChange={(e) => setAppointmentIdInput(e.target.value)}
              />
              <input
                className="cl-input mono"
                placeholder="Action Intent UUID (optional)"
                value={actionIdInput}
                onChange={(e) => setActionIdInput(e.target.value)}
              />
            </div>
            <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap" }}>
              <button type="submit" className="btn btn-primary btn-sm" disabled={busy}>
                <Search size={14} /> {busy ? "Checking..." : "Retrieve Verified Proof"}
              </button>
              <Link to="/booking" className="btn btn-secondary btn-sm">
                Book Another Slot
              </Link>
            </div>
          </form>

          {busy && (
            <div className="cl-card" style={{ borderColor: "var(--royal-blue)", background: "var(--pale-blue)", color: "var(--royal-blue)", display: "flex", gap: "0.55rem", alignItems: "center" }}>
              <Clock size={16} />
              <span>Verifying appointment read-back and TX0–TX2 proof from PostgreSQL...</span>
            </div>
          )}

          {errorMsg && (
            <div className="cl-card" style={{ background: "var(--status-urgent-bg)", borderColor: "var(--status-urgent-border)", color: "var(--status-urgent)", display: "flex", gap: "0.55rem", alignItems: "center" }}>
              <AlertCircle size={17} />
              <span>{errorMsg}</span>
            </div>
          )}

          {appointment && (
            <div className="cl-card" style={{ borderColor: "var(--status-verified-border)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.6rem", marginBottom: "1rem" }}>
                <span className="badge badge-verified">
                  <CalendarCheck size={14} /> Verified Booking Record
                </span>
                <span className="mono" style={{ fontWeight: 700, fontSize: "1.05rem", color: "var(--status-verified)" }}>
                  {appointment.booking_reference}
                </span>
              </div>

              <div className="grid-2col" style={{ fontSize: "0.92rem", color: "var(--text-dark)" }}>
                <div><strong>Hospital:</strong> {appointment.hospital.name}</div>
                <div><strong>Status:</strong> <span className="mono">{appointment.status}</span></div>
                <div><strong>Department:</strong> {appointment.department.name}</div>
                <div><strong>Doctor:</strong> {appointment.doctor.full_name}</div>
                <div><strong>Scheduled Window:</strong> <span className="mono">{appointment.slot.slot_start}</span></div>
                <div><strong>Timezone:</strong> <span className="mono">{appointment.slot.timezone}</span></div>
              </div>
            </div>
          )}

          {actionIntent && actionIntent.execution_status !== "VERIFIED_COMMITTED" && !appointment && (
            <div className="cl-card" style={{ background: "var(--status-pending-bg)", borderColor: "var(--status-pending-border)" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.6rem" }}>
                <span className="badge badge-pending">
                  <Clock size={14} /> Pending Verification — Outcome Reconciliation Active
                </span>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => loadConfirmation(appointmentIdInput, actionIdInput)}
                >
                  <RefreshCw size={14} /> Poll Recovery API
                </button>
              </div>
              <p style={{ margin: "0.65rem 0 0", fontSize: "0.88rem" }}>
                No confirmed booking is claimed until TX2 or RecoveryWorker verifies the PostgreSQL record.
              </p>
            </div>
          )}

          {actionIntent && (
            <div className="cl-card">
              <strong style={{ display: "block", marginBottom: "0.9rem" }}>
                Transaction & Recovery Proof
              </strong>
              <RecoveryTimeline action={actionIntent} />
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
