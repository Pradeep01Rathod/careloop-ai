import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertCircle,
  Calendar,
  CheckCircle2,
  Clock,
  KeyRound,
  Stethoscope,
} from "lucide-react";
import { useAuth } from "../context/AuthContext";
import type {
  DepartmentItem,
  DoctorItem,
  HospitalItem,
  SlotItem,
} from "../types/api";

export function AppointmentBookingPage() {
  const navigate = useNavigate();
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();

  const [hospitals, setHospitals] = useState<HospitalItem[]>([]);
  const [departments, setDepartments] = useState<DepartmentItem[]>([]);
  const [doctors, setDoctors] = useState<DoctorItem[]>([]);
  const [slots, setSlots] = useState<SlotItem[]>([]);

  const [hospitalId, setHospitalId] = useState("");
  const [departmentId, setDepartmentId] = useState("");
  const [doctorId, setDoctorId] = useState("");
  const [slotId, setSlotId] = useState("");
  const [reason, setReason] = useState("");
  const [confirmedCheck, setConfirmedCheck] = useState(false);

  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const idempotencyKeyRef = useRef<string | null>(null);

  useEffect(() => {
    setLoadingCatalog(true);
    client
      .listHospitals()
      .then((res) => {
        setHospitals(res.items);
        if (res.items.length > 0) {
          setHospitalId(res.items[0].id);
        }
      })
      .catch((err) => setErrorMsg(handleApiError(err)))
      .finally(() => setLoadingCatalog(false));
  }, [client, handleApiError]);

  useEffect(() => {
    if (!hospitalId) return;
    setDepartmentId("");
    setDoctorId("");
    setSlotId("");
    client
      .listDepartments(hospitalId)
      .then((res) => {
        setDepartments(res.items);
        if (res.items.length > 0) setDepartmentId(res.items[0].id);
      })
      .catch((err) => setErrorMsg(handleApiError(err)));
  }, [hospitalId, client, handleApiError]);

  useEffect(() => {
    if (!hospitalId || !departmentId) return;
    setDoctorId("");
    setSlotId("");
    client
      .listDoctors(hospitalId, departmentId)
      .then((res) => {
        setDoctors(res.items);
        if (res.items.length > 0) setDoctorId(res.items[0].id);
      })
      .catch((err) => setErrorMsg(handleApiError(err)));
  }, [hospitalId, departmentId, client, handleApiError]);

  useEffect(() => {
    if (!hospitalId || !doctorId) {
      setSlots([]);
      return;
    }
    let cancelled = false;
    setSlots([]);
    setSlotId("");
    setErrorMsg(null);
    idempotencyKeyRef.current = null;
    setConfirmedCheck(false);
    client
      .listAvailableSlots(hospitalId, doctorId)
      .then((res) => {
        if (!cancelled) setSlots(res.items);
      })
      .catch((err) => {
        if (!cancelled) setErrorMsg(handleApiError(err));
      });
    return () => {
      cancelled = true;
    };
  }, [hospitalId, doctorId, client, handleApiError]);

  const selectedHospital = hospitals.find((h) => h.id === hospitalId) ?? null;
  const selectedDepartment = departments.find((d) => d.id === departmentId) ?? null;
  const selectedDoctor = doctors.find((d) => d.id === doctorId) ?? null;
  const selectedSlot = slots.find((s) => s.id === slotId) ?? null;

  const formatSlotTime = (s: SlotItem | null) => {
    if (!s) return "None selected";
    if (s.slot_start_ist) return s.slot_start_ist;
    try {
      return new Date(s.slot_start).toLocaleString("en-IN", {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        timeZone: "Asia/Kolkata",
      });
    } catch {
      return s.slot_start;
    }
  };

  const activeStep = useMemo(() => {
    if (!slotId) return selectedDoctor ? 2 : 1;
    return confirmedCheck ? 3 : 2;
  }, [slotId, selectedDoctor, confirmedCheck]);

  const handleBook = async () => {
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    if (session.actorType !== "PATIENT") {
      setErrorMsg("Direct slot booking requires a signed-in Patient session.");
      return;
    }
    if (!hospitalId || !departmentId || !doctorId || !slotId) {
      setErrorMsg("Select a department, doctor, and available time slot first.");
      return;
    }
    if (!confirmedCheck) {
      setErrorMsg("Please check the explicit confirmation box before submitting.");
      return;
    }

    if (!idempotencyKeyRef.current) {
      idempotencyKeyRef.current = `web-book-${slotId.slice(0, 8)}-${Date.now()}`;
    }

    setSubmitting(true);
    setErrorMsg(null);
    try {
      const resp = await client.bookAppointment(
        {
          hospital_id: hospitalId,
          patient_id: session.actorId,
          department_id: departmentId,
          doctor_id: doctorId,
          slot_id: slotId,
          reason_for_visit: reason.trim() || null,
          channel: "WEB",
          idempotency_key: idempotencyKeyRef.current,
        },
        idempotencyKeyRef.current
      );
      idempotencyKeyRef.current = null;
      navigate(
        `/confirmation?id=${encodeURIComponent(resp.appointment.id)}&action=${encodeURIComponent(resp.action_intent_id)}`
      );
    } catch (err) {
      setErrorMsg(handleApiError(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">DIRECT TRANSACTIONAL SCHEDULING</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF" }}>
            Verified Appointment Booking.
          </h1>
          <p style={{ maxWidth: "42rem", fontSize: "1.02rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            Only live available slots returned by PostgreSQL are displayed. Booking sends a row-locked TX1 commit and requires TX2 read-back verification.
          </p>
        </div>
      </section>

      <section className="cl-section-offwhite cl-page-shell">
        <div className="cl-container">
          {/* Step Indicator */}
          <div className="journey-bar" style={{ marginBottom: "1.5rem" }}>
            {["1. Department", "2. Doctor", "3. Available Slot", "4. Verified Confirmation"].map((label, idx) => (
              <div
                key={label}
                className={`journey-step ${idx < activeStep ? "done" : idx === activeStep ? "active" : ""}`}
              >
                {label}
              </div>
            ))}
          </div>

          {!session && (
            <div className="cl-card" style={{ marginBottom: "1.25rem", display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "1rem", borderColor: "var(--royal-blue)" }}>
              <div>
                <strong>Patient Sign-In Required for Slot Commitment</strong>
                <div style={{ fontSize: "0.86rem", color: "var(--text-slate)", marginTop: "0.2rem" }}>
                  You can browse live hospital schedules freely, then sign in as a synthetic patient to commit a booking.
                </div>
              </div>
              <button type="button" className="btn btn-primary btn-sm" onClick={() => setAuthModalOpen(true)}>
                <KeyRound size={14} /> Sign In as Patient
              </button>
            </div>
          )}

          {errorMsg && (
            <div className="cl-card" style={{ marginBottom: "1.25rem", background: "var(--status-urgent-bg)", borderColor: "var(--status-urgent-border)", color: "var(--status-urgent)", display: "flex", gap: "0.55rem", alignItems: "center" }}>
              <AlertCircle size={17} />
              <span>{errorMsg}</span>
            </div>
          )}

          <div className="grid-2col-main">
            <div className="cl-card" style={{ display: "grid", gap: "1.2rem" }}>
              <div className="grid-2col">
                <label style={{ fontSize: "0.86rem", fontWeight: 600 }}>
                  Hospital
                  <select
                    className="cl-input"
                    style={{ marginTop: "0.35rem" }}
                    value={hospitalId}
                    onChange={(e) => setHospitalId(e.target.value)}
                    disabled={loadingCatalog}
                  >
                    {hospitals.map((h) => (
                      <option key={h.id} value={h.id}>
                        {h.name} ({h.code})
                      </option>
                    ))}
                  </select>
                </label>

                <label style={{ fontSize: "0.86rem", fontWeight: 600 }}>
                  Department
                  <select
                    className="cl-input"
                    style={{ marginTop: "0.35rem" }}
                    value={departmentId}
                    onChange={(e) => setDepartmentId(e.target.value)}
                  >
                    {departments.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.name} {d.floor_location ? `(${d.floor_location})` : ""}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div>
                <div style={{ fontSize: "0.86rem", fontWeight: 600, marginBottom: "0.5rem" }}>
                  Select Doctor
                </div>
                <div className="grid-2col">
                  {doctors.map((doc) => {
                    const selected = doc.id === doctorId;
                    return (
                      <button
                        key={doc.id}
                        type="button"
                        onClick={() => setDoctorId(doc.id)}
                        className="cl-card"
                        style={{
                          textAlign: "left",
                          cursor: "pointer",
                          padding: "1rem",
                          color: "var(--text-dark)",
                          borderColor: selected ? "var(--royal-blue)" : "var(--border-light)",
                          background: selected ? "var(--pale-blue)" : "var(--pure-white)",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", fontWeight: 600, fontSize: "0.92rem" }}>
                          <Stethoscope size={15} color="#4355E9" /> {doc.full_name}
                        </div>
                        <div style={{ fontSize: "0.82rem", color: "var(--text-slate)", marginTop: "0.25rem" }}>
                          {doc.specialization} · {doc.consultation_duration_minutes} min
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div>
                <div style={{ fontSize: "0.86rem", fontWeight: 600, marginBottom: "0.5rem" }}>
                  Available Slots (PostgreSQL Live Inventory)
                </div>
                {slots.length === 0 ? (
                  <div style={{ padding: "1rem", borderRadius: "10px", background: "var(--off-white)", border: "1px solid var(--border-light)", fontSize: "0.86rem", color: "var(--text-slate)" }}>
                    No OPEN slots currently returned for the selected doctor.
                  </div>
                ) : (
                  <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(215px, 1fr))", gap: "0.65rem" }}>
                    {slots.map((s) => {
                      const active = s.id === slotId;
                      return (
                        <button
                          key={s.id}
                          type="button"
                          onClick={() => {
                            setSlotId(s.id);
                            idempotencyKeyRef.current = null;
                          }}
                          style={{
                            padding: "0.75rem 0.85rem",
                            borderRadius: "10px",
                            border: `1px solid ${active ? "var(--royal-blue)" : "var(--border-light)"}`,
                            background: active ? "var(--pale-blue)" : "var(--pure-white)",
                            color: "var(--text-dark)",
                            cursor: "pointer",
                            textAlign: "left",
                          }}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: "0.4rem", fontWeight: 600, fontSize: "0.84rem" }}>
                            <Clock size={14} color="#4355E9" /> {formatSlotTime(s)}
                          </div>
                          <div className="mono" style={{ fontSize: "0.72rem", color: "var(--text-slate)", marginTop: "0.2rem" }}>
                            Status: {s.status}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              <label style={{ fontSize: "0.86rem", fontWeight: 600 }}>
                Reason for visit (optional)
                <input
                  className="cl-input"
                  style={{ marginTop: "0.35rem" }}
                  placeholder="e.g., Routine follow-up consultation"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
              </label>
            </div>

            <aside className="cl-card" style={{ alignSelf: "start", display: "grid", gap: "1rem" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <strong>Appointment Summary</strong>
                <span className="badge badge-blue">TX0 → TX1 → TX2</span>
              </div>

              <div style={{ display: "grid", gap: "0.55rem", fontSize: "0.88rem", color: "var(--text-slate)" }}>
                <div><strong>Hospital:</strong> {selectedHospital?.name ?? "—"}</div>
                <div><strong>Department:</strong> {selectedDepartment?.name ?? "—"}</div>
                <div><strong>Doctor:</strong> {selectedDoctor?.full_name ?? "—"}</div>
                <div>
                  <strong>Selected Slot:</strong>{" "}
                  <span className="mono">{formatSlotTime(selectedSlot)}</span>
                </div>
              </div>

              <label
                style={{
                  display: "flex",
                  gap: "0.55rem",
                  alignItems: "flex-start",
                  padding: "0.75rem",
                  borderRadius: "10px",
                  background: "var(--off-white)",
                  border: "1px solid var(--border-light)",
                  fontSize: "0.83rem",
                  cursor: "pointer",
                }}
              >
                <input
                  type="checkbox"
                  checked={confirmedCheck}
                  onChange={(e) => setConfirmedCheck(e.target.checked)}
                  style={{ marginTop: "3px" }}
                />
                <span>
                  Explicit confirmation required: confirm this slot reservation and await verified PostgreSQL TX2 read-back before displaying a booking reference.
                </span>
              </label>

              <button
                type="button"
                className="btn btn-primary"
                disabled={submitting || !slotId || !confirmedCheck}
                onClick={handleBook}
              >
                <Calendar size={16} />
                {submitting ? "Verifying Commit..." : "Confirm & Verify Appointment"}
              </button>

              <div style={{ display: "flex", alignItems: "center", gap: "0.45rem", fontSize: "0.78rem", color: "var(--text-slate)" }}>
                <CheckCircle2 size={14} color="#4355E9" />
                <span>Idempotency-Key protected against duplicate submission.</span>
              </div>
            </aside>
          </div>
        </div>
      </section>
    </div>
  );
}
