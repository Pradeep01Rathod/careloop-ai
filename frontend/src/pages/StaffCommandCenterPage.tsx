import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle,
  Clock,
  KeyRound,
  RefreshCw,
  ShieldAlert,
  UserCheck,
} from "lucide-react";
import { RecoveryTimeline } from "../components/RecoveryTimeline";
import { useAuth } from "../context/AuthContext";
import type {
  ActionIntentResponse,
  HandoffStaffOption,
  HandoffTaskDetail,
  RecoveryTaskSummary,
} from "../types/api";

type StaffTab = "all" | "urgent" | "overdue" | "recovery";

export function StaffCommandCenterPage() {
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();

  const [tab, setTab] = useState<StaffTab>("all");
  const [statusFilter, setStatusFilter] = useState("");
  const [priorityFilter, setPriorityFilter] = useState("");

  const [handoffs, setHandoffs] = useState<HandoffTaskDetail[]>([]);
  const [overdueCount, setOverdueCount] = useState(0);
  const [selectedHandoff, setSelectedHandoff] = useState<HandoffTaskDetail | null>(null);
  const [staffOptions, setStaffOptions] = useState<HandoffStaffOption[]>([]);
  const [recoveryTasks, setRecoveryTasks] = useState<RecoveryTaskSummary[]>([]);
  const [inspectedAction, setInspectedAction] = useState<ActionIntentResponse | null>(null);

  const [assignStaffId, setAssignStaffId] = useState("");
  const [resolveNotes, setResolveNotes] = useState("");
  const [loading, setLoading] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);

  const isStaff = session?.actorType === "STAFF";

  const loadData = useCallback(async () => {
    if (!session || !isStaff) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const [hRes, rRes, sRes] = await Promise.all([
        client.listHandoffs({
          resolution_status: statusFilter || undefined,
          priority: tab === "urgent" ? "URGENT" : priorityFilter || undefined,
          overdue_only: tab === "overdue",
        }),
        client.listRecoveryTasks(),
        client.listStaffOptions(),
      ]);
      setHandoffs(hRes.items);
      setOverdueCount(hRes.overdue_count);
      setRecoveryTasks(rRes.items);
      setStaffOptions(sRes.items);
      if (sRes.items.length > 0 && !assignStaffId) {
        setAssignStaffId(sRes.items[0].id);
      }
      if (selectedHandoff) {
        const refreshed = await client.getHandoff(selectedHandoff.id);
        setSelectedHandoff(refreshed);
      }
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setLoading(false);
    }
  }, [session, isStaff, client, statusFilter, priorityFilter, tab, assignStaffId, selectedHandoff, handleApiError]);

  useEffect(() => {
    loadData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session?.token, tab, statusFilter, priorityFilter]);

  const selectHandoff = async (id: string) => {
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const detail = await client.getHandoff(id);
      setSelectedHandoff(detail);
      if (detail.assigned_staff_id) {
        setAssignStaffId(detail.assigned_staff_id);
      }
    } catch (err) {
      setErrorMsg(handleApiError(err));
    }
  };

  const handleAssign = async () => {
    if (!selectedHandoff || !assignStaffId) return;
    setActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const updated = await client.assignHandoff(selectedHandoff.id, {
        staff_id: assignStaffId,
        note: "Assigned via Staff Command Center",
      });
      setSelectedHandoff(updated);
      setNoticeMsg(`Assigned to ${updated.assigned_staff_name ?? "staff"}. Acknowledgement reset to pending.`);
      await loadData();
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleAcknowledge = async () => {
    if (!selectedHandoff) return;
    setActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const updated = await client.acknowledgeHandoff(selectedHandoff.id, {
        note: "Acknowledged in Staff Command Center",
      });
      setSelectedHandoff(updated);
      setNoticeMsg(`Acknowledged at ${updated.acknowledged_at}.`);
      await loadData();
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleResolve = async () => {
    if (!selectedHandoff || !resolveNotes.trim()) return;
    setActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const updated = await client.resolveHandoff(selectedHandoff.id, {
        resolution_notes: resolveNotes.trim(),
      });
      setSelectedHandoff(updated);
      setResolveNotes("");
      setNoticeMsg("Handoff resolved and recorded in audit trail.");
      await loadData();
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleEscalateOverdue = async () => {
    setActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const res = await client.escalateOverdueHandoffs();
      setNoticeMsg(`Escalated ${res.escalated_count} overdue unacknowledged handoff(s) to supervisor.`);
      await loadData();
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setActionBusy(false);
    }
  };

  const handleInspectAction = async (actionId: string) => {
    setErrorMsg(null);
    try {
      const act = await client.getActionStatus(actionId);
      setInspectedAction(act);
    } catch (err) {
      setErrorMsg(handleApiError(err));
    }
  };

  const handleRetryRecovery = async (taskId: string) => {
    setActionBusy(true);
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const res = await client.retryRecoveryTask(taskId);
      setNoticeMsg(`Recovery attempt completed: ${res.reconciliation_outcome}`);
      if (res.task.action_intent_id) {
        await handleInspectAction(res.task.action_intent_id);
      }
      await loadData();
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setActionBusy(false);
    }
  };

  if (!session || !isStaff) {
    return (
      <div>
        <section className="cl-dark-header">
          <div className="cl-container">
            <div className="cl-eyebrow">HOSPITAL STAFF PORTAL</div>
            <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF" }}>
              Staff Command Center.
            </h1>
            <p style={{ maxWidth: "40rem", color: "var(--text-secondary-dark)", fontSize: "1rem", lineHeight: 1.65 }}>
              Role-scoped operational workspace for accountable handoffs, SLA acknowledgements, supervisor escalation, and PostgreSQL recovery reconciliation.
            </p>
          </div>
        </section>
        <section className="cl-section-offwhite cl-page-shell">
          <div className="cl-container">
            <div className="cl-card" style={{ maxWidth: "560px", margin: "0 auto", borderColor: "var(--royal-blue)" }}>
              <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", marginBottom: "0.75rem" }}>
                <ShieldAlert size={20} color="#4355E9" />
                <h2 style={{ margin: 0, fontSize: "1.2rem" }}>Staff Authorization Required</h2>
              </div>
              <p style={{ color: "#475467", fontSize: "0.9rem", lineHeight: 1.6 }}>
                {session
                  ? `Current session is scoped as ${session.actorType}. Hospital staff authorization is required to inspect handoff queues, recovery tasks, and audit logs.`
                  : "Sign in with a synthetic hospital staff profile (for example STF-SYN-001 Receptionist, STF-SYN-002 Coordinator, or STF-SYN-004 Supervisor) to access the Staff Command Center."}
              </p>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => setAuthModalOpen(true)}
              >
                <KeyRound size={15} /> Staff Sign-In
              </button>
            </div>
          </div>
        </section>
      </div>
    );
  }

  const urgentCount = handoffs.filter((h) => h.priority === "URGENT").length;

  return (
    <div className="staff-layout">
      {/* Dark Charcoal Sidebar */}
      <aside className="staff-sidebar">
        <div style={{ padding: "0.4rem 0.5rem 0.9rem", borderBottom: "1px solid rgba(248,250,252,0.12)" }}>
          <div style={{ fontSize: "0.7rem", color: "#BFC5D1", textTransform: "uppercase", letterSpacing: "0.09em" }}>
            Hospital Operations
          </div>
          <div className="mono" style={{ fontSize: "0.84rem", fontWeight: 600, marginTop: "0.25rem", color: "#FFFFFF" }}>
            NAVACARE-BLR-SYNTH
          </div>
          <div style={{ fontSize: "0.76rem", color: "#B8C8FF", marginTop: "0.2rem" }}>
            Role: {session.role}
          </div>
        </div>

        <nav style={{ display: "grid", gap: "0.35rem" }} aria-label="Staff navigation">
          <button
            type="button"
            className={`staff-nav-btn ${tab === "all" ? "active" : ""}`}
            onClick={() => setTab("all")}
          >
            <span>Handoff Queue</span>
            <span className="mono">{handoffs.length}</span>
          </button>
          <button
            type="button"
            className={`staff-nav-btn ${tab === "urgent" ? "active" : ""}`}
            onClick={() => setTab("urgent")}
          >
            <span>Urgent Cases</span>
            <span className="mono">{urgentCount}</span>
          </button>
          <button
            type="button"
            className={`staff-nav-btn ${tab === "overdue" ? "active" : ""}`}
            onClick={() => setTab("overdue")}
          >
            <span>Overdue SLAs</span>
            <span className="mono">{overdueCount}</span>
          </button>
          <button
            type="button"
            className={`staff-nav-btn ${tab === "recovery" ? "active" : ""}`}
            onClick={() => setTab("recovery")}
          >
            <span>Recovery Ledger</span>
            <span className="mono">{recoveryTasks.length}</span>
          </button>
        </nav>

        <div style={{ marginTop: "auto", paddingTop: "1rem", borderTop: "1px solid rgba(248,250,252,0.12)", display: "grid", gap: "0.55rem" }}>
          <button
            type="button"
            className="btn btn-outline-dark btn-sm"
            onClick={loadData}
            disabled={loading}
          >
            <RefreshCw size={14} /> Refresh Queue
          </button>
          <button
            type="button"
            className="btn btn-danger btn-sm"
            onClick={handleEscalateOverdue}
            disabled={actionBusy}
          >
            <AlertTriangle size={14} /> Escalate Overdue
          </button>
        </div>
      </aside>

      {/* Off-White Enterprise Workspace */}
      <main className="staff-workspace">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.75rem", marginBottom: "1.25rem" }}>
          <div>
            <h1 style={{ margin: 0, fontSize: "1.55rem" }}>Staff Command Center</h1>
            <p style={{ margin: "0.2rem 0 0", fontSize: "0.86rem", color: "#475467" }}>
              Live authorized metrics calculated from PostgreSQL handoff and recovery APIs.
            </p>
          </div>
          <span className="badge badge-blue mono">Hospital Scope: Verified</span>
        </div>

        {/* Live Calculated KPIs */}
        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: "1rem", marginBottom: "1.25rem" }}>
          <div className="cl-card" style={{ padding: "1rem 1.15rem" }}>
            <div style={{ fontSize: "0.75rem", color: "#475467", fontWeight: 600 }}>Loaded Handoffs</div>
            <div className="mono" style={{ fontSize: "1.55rem", fontWeight: 700, marginTop: "0.25rem", color: "#101828" }}>
              {handoffs.length}
            </div>
          </div>
          <div className="cl-card" style={{ padding: "1rem 1.15rem" }}>
            <div style={{ fontSize: "0.75rem", color: "#475467", fontWeight: 600 }}>Urgent Priority</div>
            <div className="mono" style={{ fontSize: "1.55rem", fontWeight: 700, marginTop: "0.25rem", color: "#DC2626" }}>
              {urgentCount}
            </div>
          </div>
          <div className="cl-card" style={{ padding: "1rem 1.15rem" }}>
            <div style={{ fontSize: "0.75rem", color: "#475467", fontWeight: 600 }}>Overdue Ack SLAs</div>
            <div className="mono" style={{ fontSize: "1.55rem", fontWeight: 700, marginTop: "0.25rem", color: "#D97706" }}>
              {overdueCount}
            </div>
          </div>
          <div className="cl-card" style={{ padding: "1rem 1.15rem" }}>
            <div style={{ fontSize: "0.75rem", color: "#475467", fontWeight: 600 }}>Recovery Ledger Tasks</div>
            <div className="mono" style={{ fontSize: "1.55rem", fontWeight: 700, marginTop: "0.25rem", color: "#4355E9" }}>
              {recoveryTasks.length}
            </div>
          </div>
        </div>

        {errorMsg && (
          <div className="badge badge-urgent" style={{ marginBottom: "0.85rem", padding: "0.55rem 0.85rem", borderRadius: "8px" }}>
            {errorMsg}
          </div>
        )}
        {noticeMsg && (
          <div className="badge badge-verified" style={{ marginBottom: "0.85rem", padding: "0.55rem 0.85rem", borderRadius: "8px" }}>
            {noticeMsg}
          </div>
        )}

        {tab === "recovery" ? (
          <div style={{ display: "grid", gap: "1rem" }}>
            <div className="cl-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.85rem" }}>
                <strong style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                  <Activity size={17} color="#4355E9" /> PostgreSQL Recovery Ledger
                </strong>
                <span className="mono" style={{ fontSize: "0.76rem", color: "#475467" }}>
                  {recoveryTasks.length} task(s)
                </span>
              </div>
              {recoveryTasks.length === 0 ? (
                <p style={{ color: "#475467", fontSize: "0.88rem" }}>
                  No recovery ledger tasks recorded in this hospital yet.
                </p>
              ) : (
                <div className="cl-table-wrap">
                  <table className="cl-table">
                    <thead>
                      <tr>
                        <th>Status</th>
                        <th>Category</th>
                        <th>Retries</th>
                        <th>Task / Idempotency</th>
                        <th>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {recoveryTasks.map((t) => (
                        <tr key={t.id}>
                          <td className="mono">{t.resolution_status}</td>
                          <td className="mono">{t.failure_category}</td>
                          <td className="mono">{t.retry_count}/{t.max_retries}</td>
                          <td className="mono" style={{ fontSize: "0.76rem" }}>
                            {t.id.slice(0, 8)} · {t.idempotency_key.slice(0, 18)}
                          </td>
                          <td>
                            <div style={{ display: "flex", gap: "0.45rem" }}>
                              {t.action_intent_id && (
                                <button
                                  type="button"
                                  className="btn btn-secondary btn-sm"
                                  onClick={() => handleInspectAction(t.action_intent_id!)}
                                >
                                  Inspect TX Timeline
                                </button>
                              )}
                              {["PENDING", "FAILED_RETRYABLE"].includes(t.resolution_status) && (
                                <button
                                  type="button"
                                  className="btn btn-primary btn-sm"
                                  onClick={() => handleRetryRecovery(t.id)}
                                  disabled={actionBusy}
                                >
                                  Trigger Retry
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>

            {inspectedAction && (
              <div className="cl-card">
                <RecoveryTimeline action={inspectedAction} />
              </div>
            )}
          </div>
        ) : (
          <div className="grid-2col-main">
            {/* Handoff Queue List */}
            <div className="cl-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.6rem", flexWrap: "wrap", marginBottom: "0.95rem" }}>
                <strong>Accountable Handoff Queue</strong>
                <div style={{ display: "flex", gap: "0.45rem", flexWrap: "wrap" }}>
                  <select
                    aria-label="Filter by status"
                    className="cl-input"
                    style={{ width: "auto", padding: "0.4rem 0.65rem", fontSize: "0.82rem" }}
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                  >
                    <option value="">All Statuses</option>
                    <option value="OPEN">OPEN</option>
                    <option value="ASSIGNED">ASSIGNED</option>
                    <option value="ACKNOWLEDGED">ACKNOWLEDGED</option>
                    <option value="ESCALATED">ESCALATED</option>
                    <option value="RESOLVED">RESOLVED</option>
                  </select>
                  <select
                    aria-label="Filter by priority"
                    className="cl-input"
                    style={{ width: "auto", padding: "0.4rem 0.65rem", fontSize: "0.82rem" }}
                    value={priorityFilter}
                    onChange={(e) => setPriorityFilter(e.target.value)}
                  >
                    <option value="">All Priorities</option>
                    <option value="URGENT">URGENT</option>
                    <option value="HIGH">HIGH</option>
                    <option value="MEDIUM">MEDIUM</option>
                    <option value="LOW">LOW</option>
                  </select>
                </div>
              </div>

              {handoffs.length === 0 ? (
                <p style={{ color: "#475467", fontSize: "0.88rem" }}>
                  No handoff tasks match the selected filters.
                </p>
              ) : (
                <div style={{ display: "grid", gap: "0.65rem" }}>
                  {handoffs.map((h) => {
                    const isSelected = selectedHandoff?.id === h.id;
                    return (
                      <button
                        key={h.id}
                        type="button"
                        onClick={() => selectHandoff(h.id)}
                        style={{
                          textAlign: "left",
                          padding: "0.9rem 1rem",
                          borderRadius: "10px",
                          background: isSelected ? "#EDF1FE" : "#F3F5FB",
                          border: `1px solid ${isSelected ? "#4355E9" : "#DCE2EE"}`,
                          color: "#101828",
                          cursor: "pointer",
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.4rem", marginBottom: "0.35rem" }}>
                          <span
                            className={`badge ${
                              h.priority === "URGENT" || h.priority === "HIGH"
                                ? "badge-urgent"
                                : "badge-neutral"
                            }`}
                          >
                            {h.priority}
                          </span>
                          <div style={{ display: "flex", gap: "0.35rem" }}>
                            {h.is_overdue && (
                              <span className="badge badge-pending">OVERDUE</span>
                            )}
                            <span className="badge badge-blue mono">{h.resolution_status}</span>
                          </div>
                        </div>
                        <div style={{ fontWeight: 600, fontSize: "0.9rem", marginBottom: "0.25rem" }}>
                          {h.escalation_reason} · <span className="mono">{h.queue_name}</span>
                        </div>
                        <div style={{ fontSize: "0.79rem", color: "#475467" }}>
                          Owner: {h.assigned_staff_name ?? "Unassigned"} · Ack:{" "}
                          {h.acknowledged_at ? "Yes" : "Pending"}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>

            {/* Handoff Detail & Actions */}
            <div className="cl-card" style={{ alignSelf: "start" }}>
              {!selectedHandoff ? (
                <div style={{ color: "#475467", fontSize: "0.88rem", padding: "2rem 0.5rem", textAlign: "center" }}>
                  Select a handoff task to inspect summary, ownership, SLA deadline, and audit history.
                </div>
              ) : (
                <div style={{ display: "grid", gap: "0.95rem" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
                    <strong>Handoff Detail</strong>
                    <span className="mono" style={{ fontSize: "0.73rem", color: "#475467" }}>
                      {selectedHandoff.id}
                    </span>
                  </div>

                  <div style={{ fontSize: "0.86rem", lineHeight: 1.55, color: "#101828", background: "#F3F5FB", padding: "0.8rem 0.9rem", borderRadius: "10px", border: "1px solid #DCE2EE" }}>
                    {selectedHandoff.summary || "No summary recorded."}
                  </div>

                  <div style={{ display: "grid", gap: "0.35rem", fontSize: "0.83rem", color: "#475467" }}>
                    <div>
                      <strong style={{ color: "#101828" }}>Assigned Owner:</strong>{" "}
                      {selectedHandoff.assigned_staff_name
                        ? `${selectedHandoff.assigned_staff_name} (${selectedHandoff.assigned_staff_role})`
                        : "Unassigned"}
                    </div>
                    <div>
                      <strong style={{ color: "#101828" }}>Acknowledgement:</strong>{" "}
                      {selectedHandoff.acknowledged_at ? (
                        <span className="mono" style={{ color: "#15803D" }}>
                          {selectedHandoff.acknowledged_at}
                        </span>
                      ) : (
                        <span style={{ color: "#D97706", fontWeight: 600 }}>Not yet acknowledged</span>
                      )}
                    </div>
                    <div>
                      <strong style={{ color: "#101828" }}>SLA Deadline:</strong>{" "}
                      <span className="mono">{selectedHandoff.escalation_deadline}</span>
                      {selectedHandoff.is_overdue && (
                        <span className="badge badge-pending" style={{ marginLeft: "0.4rem" }}>
                          OVERDUE
                        </span>
                      )}
                    </div>
                    {selectedHandoff.resolved_at && (
                      <div>
                        <strong style={{ color: "#101828" }}>Resolved At:</strong>{" "}
                        <span className="mono">{selectedHandoff.resolved_at}</span>
                      </div>
                    )}
                  </div>

                  {selectedHandoff.resolution_status !== "RESOLVED" && (
                    <div style={{ display: "grid", gap: "0.75rem", paddingTop: "0.75rem", borderTop: "1px solid #DCE2EE" }}>
                      <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
                        <select
                          aria-label="Assign staff member"
                          className="cl-input"
                          style={{ flex: 1 }}
                          value={assignStaffId}
                          onChange={(e) => setAssignStaffId(e.target.value)}
                        >
                          {staffOptions.map((st) => (
                            <option key={st.id} value={st.id}>
                              {st.full_name} ({st.role})
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={handleAssign}
                          disabled={actionBusy || !assignStaffId}
                        >
                          <UserCheck size={14} /> Assign
                        </button>
                      </div>

                      <div style={{ display: "flex", gap: "0.5rem" }}>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={handleAcknowledge}
                          disabled={actionBusy || Boolean(selectedHandoff.acknowledged_at)}
                        >
                          <Clock size={14} />{" "}
                          {selectedHandoff.acknowledged_at ? "Already Acknowledged" : "Acknowledge Task"}
                        </button>
                      </div>

                      <div style={{ display: "grid", gap: "0.45rem" }}>
                        <textarea
                          rows={2}
                          className="cl-input"
                          placeholder="Resolution notes (requires prior acknowledgement)..."
                          value={resolveNotes}
                          onChange={(e) => setResolveNotes(e.target.value)}
                        />
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={handleResolve}
                          disabled={
                            actionBusy ||
                            !selectedHandoff.acknowledged_at ||
                            resolveNotes.trim().length < 2
                          }
                        >
                          <CheckCircle size={14} /> Resolve Handoff
                        </button>
                      </div>
                    </div>
                  )}

                  {/* Audit History */}
                  <div style={{ paddingTop: "0.75rem", borderTop: "1px solid #DCE2EE" }}>
                    <strong style={{ fontSize: "0.84rem" }}>Audit History</strong>
                    {selectedHandoff.audit_history.length === 0 ? (
                      <p style={{ fontSize: "0.78rem", color: "#475467", margin: "0.35rem 0 0" }}>
                        No audit events loaded.
                      </p>
                    ) : (
                      <div style={{ display: "grid", gap: "0.35rem", marginTop: "0.45rem" }}>
                        {selectedHandoff.audit_history.map((ev) => (
                          <div
                            key={ev.id}
                            className="mono"
                            style={{
                              fontSize: "0.72rem",
                              padding: "0.45rem 0.65rem",
                              background: "#F3F5FB",
                              border: "1px solid #DCE2EE",
                              borderRadius: "8px",
                            }}
                          >
                            <div>
                              <strong style={{ color: "#4355E9" }}>{ev.event_type}</strong> · {ev.actor_type}
                            </div>
                            <div style={{ color: "#475467" }}>{ev.occurred_at}</div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
