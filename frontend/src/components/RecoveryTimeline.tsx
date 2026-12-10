import { AlertTriangle, CheckCircle2, Clock, UserCheck, XCircle } from "lucide-react";
import type { ActionIntentResponse } from "../types/api";

interface RecoveryTimelineProps {
  action: ActionIntentResponse;
  dark?: boolean;
}

function classifyOutcome(action: ActionIntentResponse): {
  label: string;
  badgeClass: string;
  description: string;
} {
  if (action.execution_status === "VERIFIED_COMMITTED") {
    return {
      label: "VERIFIED COMMITTED",
      badgeClass: "badge-verified",
      description: "PostgreSQL transaction committed and read-back verified.",
    };
  }
  if (
    action.handoff_task ||
    action.recovery_task?.resolution_status === "ESCALATED_TO_HANDOFF"
  ) {
    return {
      label: "UNRESOLVED — ESCALATED TO STAFF",
      badgeClass: "badge-urgent",
      description:
        "Automatic recovery exhausted or uncertain; escalated to named hospital staff.",
    };
  }
  if (
    action.execution_status === "FAILED" ||
    action.execution_status === "CANCELLED"
  ) {
    return {
      label: "DEFINITIVELY REJECTED",
      badgeClass: "badge-urgent",
      description: "Action failed or was cancelled without creating an appointment.",
    };
  }
  return {
    label: "PENDING RECONCILIATION",
    badgeClass: "badge-pending",
    description: "Outcome unconfirmed; RecoveryWorker inspects PostgreSQL evidence safely.",
  };
}

export function RecoveryTimeline({ action, dark = false }: RecoveryTimelineProps) {
  const outcome = classifyOutcome(action);
  const mutedColor = dark ? "#BFC5D1" : "#475467";

  const tx2Done = action.execution_status === "VERIFIED_COMMITTED";
  const tx2Failed = action.execution_status === "FAILED" || action.execution_status === "CANCELLED";
  const recStatus = action.recovery_task?.resolution_status ?? "NOT_NEEDED";
  const hasHandoff = Boolean(action.handoff_task);

  const steps = [
    {
      code: "TX0",
      title: "Intent Recorded",
      status: "RECORDED",
      detail: `Key: ${action.idempotency_key.slice(0, 20)}...`,
      toneClass: "tx-step--active",
      icon: <CheckCircle2 size={15} color="#4355E9" />,
    },
    {
      code: "TX1",
      title: "Hospital Transaction",
      status: action.action_type,
      detail: `State: ${action.logical_state}`,
      toneClass: "tx-step--active",
      icon: <CheckCircle2 size={15} color="#4355E9" />,
    },
    {
      code: "TX2",
      title: "Commit Verification",
      status: action.execution_status,
      detail: action.result_entity_id
        ? `Entity: ${action.result_entity_id.slice(0, 8)}`
        : action.error_code ?? "Awaiting proof",
      toneClass: tx2Done
        ? "tx-step--verified"
        : tx2Failed
          ? "tx-step--urgent"
          : "tx-step--pending",
      icon: tx2Done ? (
        <CheckCircle2 size={15} color="#15803D" />
      ) : tx2Failed ? (
        <XCircle size={15} color="#DC2626" />
      ) : (
        <Clock size={15} color="#D97706" />
      ),
    },
    {
      code: "RECOVERY",
      title: "Reconciliation",
      status: recStatus,
      detail: action.recovery_task
        ? `Attempts: ${action.recovery_task.retry_count}/${action.recovery_task.max_retries}`
        : "Not triggered",
      toneClass:
        recStatus === "RECONCILED"
          ? "tx-step--verified"
          : action.recovery_task
            ? "tx-step--pending"
            : "",
      icon:
        recStatus === "RECONCILED" ? (
          <CheckCircle2 size={15} color="#15803D" />
        ) : action.recovery_task ? (
          <AlertTriangle size={15} color="#D97706" />
        ) : (
          <Clock size={15} color={mutedColor} />
        ),
    },
    {
      code: "HANDOFF",
      title: "Final Outcome",
      status: hasHandoff
        ? String(action.handoff_task?.resolution_status ?? "ASSIGNED")
        : tx2Done
          ? "NOT_NEEDED"
          : "MONITORING",
      detail: hasHandoff
        ? action.handoff_task?.acknowledged_at
          ? "Staff acknowledged"
          : "Awaiting staff ack"
        : tx2Done
          ? "Verified without escalation"
          : "No escalation created",
      toneClass: hasHandoff
        ? "tx-step--urgent"
        : tx2Done
          ? "tx-step--verified"
          : "",
      icon: hasHandoff ? (
        <UserCheck size={15} color="#DC2626" />
      ) : tx2Done ? (
        <CheckCircle2 size={15} color="#15803D" />
      ) : (
        <Clock size={15} color={mutedColor} />
      ),
    },
  ];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "0.95rem" }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          flexWrap: "wrap",
          gap: "0.5rem",
        }}
      >
        <div>
          <span className={`badge ${outcome.badgeClass}`}>{outcome.label}</span>
          <p style={{ margin: "0.35rem 0 0", fontSize: "0.82rem", color: mutedColor }}>
            {outcome.description}
          </p>
        </div>
        <span className="mono" style={{ fontSize: "0.75rem", color: mutedColor }}>
          Action: {action.id}
        </span>
      </div>

      <div className="tx-timeline">
        {steps.map((st) => (
          <div
            key={st.code}
            className={dark ? "tx-step-dark" : `tx-step ${st.toneClass}`}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: "0.35rem",
              }}
            >
              <span
                className="mono"
                style={{
                  fontSize: "0.72rem",
                  fontWeight: 700,
                  color: dark ? "#B8C8FF" : "#4355E9",
                }}
              >
                {st.code}
              </span>
              {st.icon}
            </div>
            <div style={{ fontWeight: 600, fontSize: "0.86rem", marginBottom: "0.25rem" }}>
              {st.title}
            </div>
            <div className="mono" style={{ fontSize: "0.73rem", marginBottom: "0.2rem" }}>
              {st.status}
            </div>
            <div style={{ fontSize: "0.74rem", color: mutedColor }}>{st.detail}</div>
          </div>
        ))}
      </div>

      {action.recovery_task && action.recovery_task.attempt_history.length > 0 && (
        <div style={{ fontSize: "0.78rem", color: mutedColor }}>
          <strong>Recovery Attempts:</strong>
          <div style={{ display: "grid", gap: "0.35rem", marginTop: "0.35rem" }}>
            {action.recovery_task.attempt_history.map((att, idx) => (
              <div
                key={idx}
                className="mono"
                style={{
                  padding: "0.45rem 0.65rem",
                  borderRadius: "8px",
                  background: dark ? "#12151D" : "#F3F5FB",
                  border: dark ? "1px solid rgba(248,250,252,0.1)" : "1px solid #DCE2EE",
                  fontSize: "0.72rem",
                }}
              >
                #{String(att.attempt ?? idx + 1)} · {String(att.outcome ?? "")} ·{" "}
                {String(att.worker_id ?? "")} · {String(att.detail ?? "")}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
