import { useEffect, useState } from "react";
import { Activity, AlertCircle, KeyRound, Search } from "lucide-react";
import { RecoveryTimeline } from "../components/RecoveryTimeline";
import { useAuth } from "../context/AuthContext";
import type { ActionIntentResponse, RecoveryTaskSummary } from "../types/api";

export function RecoveryLedgerPage() {
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();
  const [actionId, setActionId] = useState("");
  const [action, setAction] = useState<ActionIntentResponse | null>(null);
  const [staffTasks, setStaffTasks] = useState<RecoveryTaskSummary[]>([]);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (session?.actorType === "STAFF") {
      client
        .listRecoveryTasks()
        .then((res) => setStaffTasks(res.items))
        .catch(() => {});
    } else {
      setStaffTasks([]);
    }
  }, [session, client]);

  const inspectAction = async (targetId: string) => {
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    if (!targetId.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await client.getActionStatus(targetId.trim());
      setAction(res);
    } catch (err) {
      setAction(null);
      setErrorMsg(handleApiError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">RECOVERY LEDGER</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF" }}>
            Durable Intent & Recovery Timeline.
          </h1>
          <p style={{ maxWidth: "42rem", fontSize: "1.02rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            Inspect TX0 (Intent), TX1 (Hospital Transaction), TX2 (Fresh Read-Back Verification), Recovery Reconciliation, and Staff Handoff Escalation from live backend evidence.
          </p>
        </div>
      </section>

      <section className="cl-section-offwhite cl-page-shell">
        <div className="cl-container" style={{ display: "grid", gap: "1.5rem" }}>
          {!session && (
            <div className="cl-card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "1rem", borderColor: "var(--royal-blue)" }}>
              <div>
                <strong>Authenticated Lookup Required</strong>
                <div style={{ fontSize: "0.86rem", color: "var(--text-slate)" }}>
                  Sign in as a synthetic patient or staff member to inspect action intent recovery trails.
                </div>
              </div>
              <button type="button" className="btn btn-primary btn-sm" onClick={() => setAuthModalOpen(true)}>
                <KeyRound size={14} /> Synthetic Sign-In
              </button>
            </div>
          )}

          <form
            className="cl-card"
            onSubmit={(e) => {
              e.preventDefault();
              inspectAction(actionId);
            }}
            style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", alignItems: "center" }}
          >
            <input
              className="cl-input mono"
              style={{ flex: "1 1 300px" }}
              placeholder="Enter Action Intent UUID (TX0–TX2)..."
              value={actionId}
              onChange={(e) => setActionId(e.target.value)}
            />
            <button type="submit" className="btn btn-primary" disabled={busy}>
              <Search size={15} /> {busy ? "Loading..." : "Inspect Timeline"}
            </button>
          </form>

          {errorMsg && (
            <div className="cl-card" style={{ background: "var(--status-urgent-bg)", borderColor: "var(--status-urgent-border)", color: "var(--status-urgent)", display: "flex", gap: "0.55rem", alignItems: "center" }}>
              <AlertCircle size={17} />
              <span>{errorMsg}</span>
            </div>
          )}

          {action && (
            <div className="cl-card">
              <RecoveryTimeline action={action} />
            </div>
          )}

          {staffTasks.length > 0 && (
            <div className="cl-card">
              <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.9rem" }}>
                <Activity size={17} color="#4355E9" />
                <strong>Recent Hospital Recovery Tasks ({staffTasks.length})</strong>
              </div>
              <div className="cl-table-wrap">
                <table className="cl-table">
                  <thead>
                    <tr>
                      <th>Resolution</th>
                      <th>Failure Category</th>
                      <th>Attempts</th>
                      <th>Action Intent</th>
                      <th>Inspect</th>
                    </tr>
                  </thead>
                  <tbody>
                    {staffTasks.map((t) => (
                      <tr key={t.id}>
                        <td className="mono">{t.resolution_status}</td>
                        <td className="mono">{t.failure_category}</td>
                        <td className="mono">{t.retry_count}/{t.max_retries}</td>
                        <td className="mono">{t.action_intent_id ?? "—"}</td>
                        <td>
                          {t.action_intent_id && (
                            <button
                              type="button"
                              className="btn btn-secondary btn-sm"
                              onClick={() => {
                                setActionId(t.action_intent_id!);
                                inspectAction(t.action_intent_id!);
                              }}
                            >
                              View TX0–TX2
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
