import {
  AlertTriangle,
  BookOpen,
  CalendarCheck,
  Clock,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import type {
  ActionIntentResponse,
  KnowledgeSourceRef,
  PendingConfirmationView,
} from "../types/api";

interface AppointmentStatusCardProps {
  currentState: string;
  pendingConfirmation: PendingConfirmationView | null;
  verifiedActionResult: Record<string, unknown> | null;
  recoveryStatus: Record<string, unknown> | null;
  handoffStatus: Record<string, unknown> | null;
  knowledgeSources: KnowledgeSourceRef[];
  polledAction: ActionIntentResponse | null;
  onConfirmAction?: () => void;
  onChangeAction?: () => void;
  onRefreshRecovery?: (actionId: string) => void;
  busy?: boolean;
}

export function AppointmentStatusCard({
  currentState,
  pendingConfirmation,
  verifiedActionResult,
  recoveryStatus,
  handoffStatus,
  knowledgeSources,
  polledAction,
  onConfirmAction,
  onChangeAction,
  onRefreshRecovery,
  busy = false,
}: AppointmentStatusCardProps) {
  const verifiedRef =
    typeof verifiedActionResult?.booking_reference === "string"
      ? verifiedActionResult.booking_reference
      : null;

  const actionId =
    typeof recoveryStatus?.action_intent_id === "string"
      ? recoveryStatus.action_intent_id
      : null;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
      {/* Urgent Escalation Card */}
      {currentState === "URGENT_ESCALATION" && (
        <div
          className="cl-card"
          style={{
            background: "#fef2f2",
            borderColor: "#fecaca",
            color: "#991b1b",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem", marginBottom: "0.45rem" }}>
            <ShieldAlert size={18} />
            <strong>Urgent Medical Attention Advised</strong>
          </div>
          <p style={{ margin: 0, fontSize: "0.86rem", lineHeight: 1.5 }}>
            Routine booking was interrupted immediately. CareLoop has NOT contacted emergency responders on your behalf—please call <strong>112</strong> or go to the nearest casualty desk.
          </p>
          {handoffStatus && (
            <div style={{ marginTop: "0.65rem", fontSize: "0.79rem" }}>
              Queue: <span className="mono">{String(handoffStatus.queue_name ?? "EMERGENCY_TRIAGE_QUEUE")}</span> ·{" "}
              Acknowledged:{" "}
              <strong>
                {handoffStatus.acknowledged_at
                  ? String(handoffStatus.acknowledged_at)
                  : "Not yet acknowledged by staff"}
              </strong>
            </div>
          )}
        </div>
      )}

      {/* Explicit Confirmation Required Card */}
      {currentState === "AWAITING_CONFIRMATION" && pendingConfirmation && (
        <div
          className="cl-card"
          style={{ borderColor: "#4355E9", background: "#EDF1FE" }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.55rem" }}>
            <span className="badge badge-blue">Explicit Confirmation Required</span>
            <span className="mono" style={{ fontSize: "0.74rem", color: "#486581" }}>
              {pendingConfirmation.action_type}
            </span>
          </div>
          <p style={{ margin: "0 0 0.75rem", fontSize: "0.9rem", lineHeight: 1.5 }}>
            {pendingConfirmation.summary}
          </p>
          <div style={{ display: "grid", gap: "0.35rem", fontSize: "0.82rem", color: "#334e68", marginBottom: "0.85rem" }}>
            <div>
              <strong>Hospital:</strong> NavaCare General Hospital (Synthetic Demo)
            </div>
            {Boolean(pendingConfirmation.details.slot_start || pendingConfirmation.details.new_slot_start) && (
              <div>
                <strong>Appointment Time:</strong>{" "}
                <span className="mono">
                  {String(
                    pendingConfirmation.details.slot_start ??
                      pendingConfirmation.details.new_slot_start
                  )}
                </span>
              </div>
            )}
          </div>
          {(onConfirmAction || onChangeAction) && (
            <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
              {onConfirmAction && (
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={onConfirmAction}
                  disabled={busy}
                >
                  Confirm &amp; Commit
                </button>
              )}
              {onChangeAction && (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={onChangeAction}
                  disabled={busy}
                >
                  Change Selection
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {/* Verified Appointment Card (ONLY when verified_action_result confirms commit) */}
      {verifiedRef && verifiedActionResult && (
        <div
          className="cl-card"
          style={{
            background: "#EEF7F1",
            borderColor: "#BBF7D0",
            color: "#15803D",
          }}
        >
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.6rem" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
              <CalendarCheck size={18} />
              <strong>Verified Appointment Confirmed</strong>
            </div>
            <span className="badge badge-verified mono">{verifiedRef}</span>
          </div>
          <div style={{ display: "grid", gap: "0.38rem", fontSize: "0.85rem" }}>
            <div>
              <strong>Hospital:</strong> NavaCare General Hospital (Synthetic Demo)
            </div>
            {Boolean(verifiedActionResult.department_name) && (
              <div>
                <strong>Department:</strong> {String(verifiedActionResult.department_name)}
              </div>
            )}
            {Boolean(verifiedActionResult.doctor_name) && (
              <div>
                <strong>Doctor:</strong> {String(verifiedActionResult.doctor_name)}
              </div>
            )}
            {Boolean(verifiedActionResult.slot_start_ist) && (
              <div>
                <strong>Time (IST):</strong>{" "}
                <span className="mono">{String(verifiedActionResult.slot_start_ist)}</span>
              </div>
            )}
            <div>
              <strong>Database Status:</strong>{" "}
              <span className="mono">{String(verifiedActionResult.status ?? "CONFIRMED")}</span>
            </div>
          </div>
        </div>
      )}

      {/* Pending Verification / Unknown Outcome Card */}
      {(currentState === "PENDING_VERIFICATION" ||
        currentState === "RECOVERY_IN_PROGRESS") && (
        <div
          className="cl-card"
          style={{
            background: "#fffbeb",
            borderColor: "#fde68a",
            color: "#92400e",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", marginBottom: "0.45rem" }}>
            <Clock size={18} />
            <strong>Verification Pending — No Duplicate Created</strong>
          </div>
          <p style={{ margin: "0 0 0.65rem", fontSize: "0.85rem", lineHeight: 1.5 }}>
            Your action was submitted, but database confirmation is pending reconciliation. CareLoop will not create a duplicate appointment.
          </p>
          {actionId && (
            <div style={{ fontSize: "0.78rem", marginBottom: "0.65rem" }}>
              Action ID: <span className="mono">{actionId}</span>
            </div>
          )}
          {polledAction && (
            <div
              style={{
                background: "#ffffff",
                border: "1px solid #fde68a",
                borderRadius: "8px",
                padding: "0.55rem 0.7rem",
                fontSize: "0.8rem",
                marginBottom: "0.65rem",
              }}
            >
              Recovery Status:{" "}
              <strong className="mono">{polledAction.execution_status}</strong>
              {polledAction.recovery_task && (
                <span>
                  {" "}
                  (Task: <span className="mono">{polledAction.recovery_task.resolution_status}</span>)
                </span>
              )}
            </div>
          )}
          {actionId && onRefreshRecovery && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => onRefreshRecovery(actionId)}
              disabled={busy}
            >
              <RefreshCw size={14} /> Check Recovery Status
            </button>
          )}
        </div>
      )}

      {/* Human Handoff Card */}
      {currentState === "HUMAN_HANDOFF" && handoffStatus && (
        <div className="cl-card">
          <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", marginBottom: "0.45rem" }}>
            <AlertTriangle size={17} color="#92400e" />
            <strong>Staff Handoff Assigned</strong>
          </div>
          <div style={{ display: "grid", gap: "0.3rem", fontSize: "0.83rem", color: "#334e68" }}>
            <div>
              <strong>Handoff ID:</strong>{" "}
              <span className="mono">{String(handoffStatus.id)}</span>
            </div>
            <div>
              <strong>Queue:</strong>{" "}
              <span className="mono">{String(handoffStatus.queue_name ?? "RECEPTION_DESK")}</span>
            </div>
            <div>
              <strong>Status:</strong>{" "}
              <span className="mono">{String(handoffStatus.resolution_status ?? "ASSIGNED")}</span>
            </div>
            <div>
              <strong>Staff Acknowledgement:</strong>{" "}
              {handoffStatus.acknowledged_at
                ? String(handoffStatus.acknowledged_at)
                : "Not yet acknowledged by staff"}
            </div>
          </div>
        </div>
      )}

      {/* Grounded Knowledge Sources Card */}
      {knowledgeSources.length > 0 && (
        <div className="cl-card">
          <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", marginBottom: "0.65rem" }}>
            <BookOpen size={16} color="#4355E9" />
            <strong style={{ fontSize: "0.9rem" }}>Approved Hospital Sources</strong>
          </div>
          <div style={{ display: "grid", gap: "0.6rem" }}>
            {knowledgeSources.map((src) => (
              <div
                key={src.chunk_id}
                style={{
                  padding: "0.65rem 0.8rem",
                  background: "#F3F5FB",
                  border: "1px solid #DCE2EE",
                  borderRadius: "10px",
                  fontSize: "0.8rem",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem", marginBottom: "0.25rem" }}>
                  <strong>{src.title}</strong>
                  <span className="badge badge-blue mono">
                    {Math.round(src.similarity * 100)}%
                  </span>
                </div>
                <div className="mono" style={{ fontSize: "0.73rem", color: "#486581", marginBottom: "0.3rem" }}>
                  {src.doc_code} · {src.source_reference} · v{src.version}
                </div>
                <div style={{ color: "#334e68", lineHeight: 1.45 }}>{src.excerpt}</div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
