"""Idempotent synthetic hospital seed data for CareLoop AI (Phase 2).

All records are strictly fictional and marked synthetic. Scheduling uses the
Asia/Kolkata timezone and timezone-aware timestamps. No AI provider calls are
made; knowledge_chunks embeddings remain NULL until Phase 7.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
import hashlib
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.session import get_session_factory, managed_transaction
from app.models import (
    AppointmentSlot,
    Department,
    Doctor,
    Hospital,
    KnowledgeChunk,
    KnowledgeDocument,
    Patient,
    StaffProfile,
)

IST = ZoneInfo("Asia/Kolkata")
_SEED_NAMESPACE = uuid.UUID("7f3b9c5a-2b1e-4d8a-9c44-5b6e2f1a8d01")

HOSPITAL_CODE = "NAVACARE-BLR-SYNTH"


def _seed_uuid(key: str) -> uuid.UUID:
    return uuid.uuid5(_SEED_NAMESPACE, key)


def _sha256(text_value: str) -> str:
    return hashlib.sha256(text_value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SeedSummary:
    """Actual persisted counts for the seeded synthetic hospital."""

    hospital_id: str
    hospitals: int
    departments: int
    doctors: int
    staff_profiles: int
    patients: int
    appointment_slots: int
    knowledge_documents: int
    knowledge_chunks: int

    def as_dict(self) -> dict[str, int | str]:
        return asdict(self)


def seed_synthetic_hospital(
    session: Session,
    *,
    anchor_date: date | None = None,
) -> SeedSummary:
    """Insert synthetic hospital reference data idempotently.

    Running this function multiple times on the same date/anchor_date does not
    duplicate any records.
    """
    start_date = anchor_date or (datetime.now(IST).date() + timedelta(days=1))
    now_ist = datetime.now(IST)

    hospital_id = _seed_uuid(f"hospital:{HOSPITAL_CODE}")

    with managed_transaction(session):
        # 1. Fictional Hospital
        session.execute(
            pg_insert(Hospital)
            .values(
                id=hospital_id,
                code=HOSPITAL_CODE,
                name="NavaCare General Hospital (Synthetic Demo)",
                timezone="Asia/Kolkata",
                phone="+91-80-4000-0100",
                address="100 Synthetic Health Campus, Indiranagar, Bengaluru 560038 (Fictional)",
                is_synthetic=True,
                is_active=True,
                settings_json={
                    "synthetic_notice": "Fictional demonstration hospital only",
                    "default_language": "en",
                    "supported_languages": ["en", "hi", "kn"],
                    "working_hours_ist": "08:00-20:00",
                },
            )
            .on_conflict_do_nothing(index_elements=["code"])
        )
        hospital_id = session.execute(
            select(Hospital.id).where(Hospital.code == HOSPITAL_CODE)
        ).scalar_one()

        # 2. Six Departments
        departments_spec = [
            ("GEN-MED", "General Medicine", "Primary adult outpatient consultations and preventive care", "Block A, Floor 1"),
            ("CARDIO", "Cardiology", "Non-invasive cardiac evaluation and outpatient follow-ups", "Block B, Floor 2"),
            ("ORTHO", "Orthopedics", "Joint, spine, and sports injury outpatient clinic", "Block A, Floor 2"),
            ("PEDS", "Pediatrics", "Outpatient child health, growth monitoring, and immunizations", "Block C, Floor 1"),
            ("OBGYN", "Gynecology & Obstetrics", "Women's health and antenatal outpatient consultations", "Block C, Floor 2"),
            ("ENT", "ENT (Ear, Nose & Throat)", "Otorhinolaryngology outpatient evaluations", "Block B, Floor 1"),
        ]
        dept_rows = [
            {
                "id": _seed_uuid(f"department:{HOSPITAL_CODE}:{code}"),
                "hospital_id": hospital_id,
                "code": code,
                "name": name,
                "description": desc,
                "floor_location": floor,
                "is_active": True,
            }
            for code, name, desc, floor in departments_spec
        ]
        session.execute(
            pg_insert(Department)
            .values(dept_rows)
            .on_conflict_do_nothing(index_elements=["hospital_id", "code"])
        )
        dept_map = dict(
            session.execute(
                select(Department.code, Department.id).where(Department.hospital_id == hospital_id)
            ).all()
        )

        # 3. Twelve Fictional Doctors (2 per department)
        doctors_spec = [
            ("DOC-SYN-001", "GEN-MED", "Dr. Aarav Kulkarni (Synthetic)", "Internal Medicine", "MD (General Medicine)", 20, ["en", "kn", "hi"]),
            ("DOC-SYN-002", "GEN-MED", "Dr. Meenakshi Nair (Synthetic)", "Family Medicine", "MBBS, DNB", 20, ["en", "hi"]),
            ("DOC-SYN-003", "CARDIO", "Dr. Vikramaditya Rao (Synthetic)", "Clinical Cardiology", "MD, DM (Cardiology)", 30, ["en", "kn"]),
            ("DOC-SYN-004", "CARDIO", "Dr. Ananya Deshmukh (Synthetic)", "Preventive Cardiology", "MD, DNB (Cardiology)", 30, ["en", "hi"]),
            ("DOC-SYN-005", "ORTHO", "Dr. Siddharth Menon (Synthetic)", "Joint & Sports Orthopedics", "MS (Orthopedics)", 20, ["en", "kn"]),
            ("DOC-SYN-006", "ORTHO", "Dr. Kavita Hegde (Synthetic)", "Spine & Trauma Orthopedics", "MS (Ortho), DNB", 20, ["en", "kn", "hi"]),
            ("DOC-SYN-007", "PEDS", "Dr. Rohan Chatterjee (Synthetic)", "General Pediatrics", "MD (Pediatrics)", 20, ["en", "hi"]),
            ("DOC-SYN-008", "PEDS", "Dr. Priya Sundaram (Synthetic)", "Pediatric Care & Immunization", "DCH, DNB (Pediatrics)", 20, ["en", "kn"]),
            ("DOC-SYN-009", "OBGYN", "Dr. Nandini Iyer (Synthetic)", "Obstetrics & Gynecology", "MS (OBG)", 30, ["en", "kn", "hi"]),
            ("DOC-SYN-010", "OBGYN", "Dr. Farhan Qureshi (Synthetic)", "Maternal Health", "MD (OBG)", 30, ["en", "hi"]),
            ("DOC-SYN-011", "ENT", "Dr. Devika Shetty (Synthetic)", "ENT & Sinus Care", "MS (ENT)", 20, ["en", "kn"]),
            ("DOC-SYN-012", "ENT", "Dr. Nikhil Bansal (Synthetic)", "Audiology & ENT", "MS (ENT), DNB", 20, ["en", "hi"]),
        ]
        doctor_rows = [
            {
                "id": _seed_uuid(f"doctor:{HOSPITAL_CODE}:{emp_code}"),
                "hospital_id": hospital_id,
                "department_id": dept_map[dept_code],
                "employee_code": emp_code,
                "full_name": full_name,
                "specialization": spec,
                "qualification": qual,
                "consultation_duration_minutes": dur,
                "languages_spoken": langs,
                "is_active": True,
            }
            for emp_code, dept_code, full_name, spec, qual, dur, langs in doctors_spec
        ]
        session.execute(
            pg_insert(Doctor)
            .values(doctor_rows)
            .on_conflict_do_nothing(index_elements=["hospital_id", "employee_code"])
        )
        doctor_rows_db = session.execute(
            select(
                Doctor.id,
                Doctor.employee_code,
                Doctor.department_id,
                Doctor.consultation_duration_minutes,
            ).where(Doctor.hospital_id == hospital_id)
        ).all()

        # 4. Four Fictional Hospital Staff
        staff_spec = [
            ("STF-SYN-001", "GEN-MED", "Lakshmi Narayan (Synthetic)", "RECEPTIONIST", "reception.synth@navacare.example", "+91-80-4000-0111"),
            ("STF-SYN-002", None, "Arjun Verma (Synthetic)", "COORDINATOR", "coordinator.synth@navacare.example", "+91-80-4000-0112"),
            ("STF-SYN-003", "GEN-MED", "Deepa Thomas (Synthetic)", "NURSE_TRIAGE", "triage.synth@navacare.example", "+91-80-4000-0113"),
            ("STF-SYN-004", None, "Rajeshwari Gowda (Synthetic)", "SUPERVISOR", "supervisor.synth@navacare.example", "+91-80-4000-0114"),
        ]
        staff_rows = [
            {
                "id": _seed_uuid(f"staff:{HOSPITAL_CODE}:{staff_code}"),
                "hospital_id": hospital_id,
                "department_id": dept_map[dept_code] if dept_code else None,
                "staff_code": staff_code,
                "full_name": full_name,
                "role": role,
                "email": email,
                "phone": phone,
                "on_duty": True,
                "is_active": True,
            }
            for staff_code, dept_code, full_name, role, email, phone in staff_spec
        ]
        session.execute(
            pg_insert(StaffProfile)
            .values(staff_rows)
            .on_conflict_do_nothing(index_elements=["hospital_id", "staff_code"])
        )
        supervisor_id = session.execute(
            select(StaffProfile.id).where(
                StaffProfile.hospital_id == hospital_id,
                StaffProfile.staff_code == "STF-SYN-004",
            )
        ).scalar_one()

        # 5. Ten Synthetic Patients
        patients_spec = [
            ("MRN-SYN-1001", "Aditi Sharma (Synthetic)", "+91-90000-10001", date(1991, 4, 12), "Female", "en"),
            ("MRN-SYN-1002", "Karthik Bhat (Synthetic)", "+91-90000-10002", date(1985, 8, 23), "Male", "kn"),
            ("MRN-SYN-1003", "Sana Khan (Synthetic)", "+91-90000-10003", date(1994, 1, 19), "Female", "hi"),
            ("MRN-SYN-1004", "Pranav Joshi (Synthetic)", "+91-90000-10004", date(1978, 11, 5), "Male", "en"),
            ("MRN-SYN-1005", "Meera Krishnan (Synthetic)", "+91-90000-10005", date(1966, 7, 30), "Female", "en"),
            ("MRN-SYN-1006", "Harish Gowda (Synthetic)", "+91-90000-10006", date(1989, 2, 14), "Male", "kn"),
            ("MRN-SYN-1007", "Neha Kapoor (Synthetic)", "+91-90000-10007", date(1997, 9, 8), "Female", "hi"),
            ("MRN-SYN-1008", "Suresh Patel (Synthetic)", "+91-90000-10008", date(1972, 12, 21), "Male", "hi"),
            ("MRN-SYN-1009", "Divya Menon (Synthetic)", "+91-90000-10009", date(1983, 5, 17), "Female", "en"),
            ("MRN-SYN-1010", "Varun Reddy (Synthetic)", "+91-90000-10010", date(2001, 3, 27), "Male", "en"),
        ]
        patient_rows = [
            {
                "id": _seed_uuid(f"patient:{HOSPITAL_CODE}:{mrn}"),
                "hospital_id": hospital_id,
                "mrn": mrn,
                "full_name": full_name,
                "phone": phone,
                "date_of_birth": dob,
                "gender": gender,
                "preferred_language": lang,
                "is_synthetic": True,
                "is_active": True,
            }
            for mrn, full_name, phone, dob, gender, lang in patients_spec
        ]
        session.execute(
            pg_insert(Patient)
            .values(patient_rows)
            .on_conflict_do_nothing(index_elements=["hospital_id", "mrn"])
        )

        # 6. Future Appointment Slots (Asia/Kolkata, 3 upcoming days x 4 slots per doctor = 144 slots)
        slot_times = [time(9, 30), time(10, 30), time(14, 0), time(15, 30)]
        slot_rows = []
        for doc_id, emp_code, dept_id, duration_mins in doctor_rows_db:
            for day_offset in range(3):
                slot_day = start_date + timedelta(days=day_offset)
                for start_t in slot_times:
                    slot_start = datetime.combine(slot_day, start_t, tzinfo=IST)
                    slot_end = slot_start + timedelta(minutes=duration_mins)
                    slot_rows.append(
                        {
                            "id": _seed_uuid(
                                f"slot:{HOSPITAL_CODE}:{emp_code}:{slot_start.isoformat()}"
                            ),
                            "hospital_id": hospital_id,
                            "department_id": dept_id,
                            "doctor_id": doc_id,
                            "slot_start": slot_start,
                            "slot_end": slot_end,
                            "status": "AVAILABLE",
                            "hold_expires_at": None,
                            "version": 1,
                        }
                    )
        session.execute(
            pg_insert(AppointmentSlot)
            .values(slot_rows)
            .on_conflict_do_nothing(
                index_elements=["hospital_id", "doctor_id", "slot_start"]
            )
        )

        # 7. Fictional Hospital Policies and Knowledge Documents (+ unembedded chunks)
        docs_spec = [
            (
                "POL-SYN-OPD-001",
                None,
                "Outpatient Appointment Booking & Rescheduling Policy (Synthetic)",
                "POLICY",
                "SYNTH-SOP-OPD-v1",
                (
                    "NavaCare General Hospital (Synthetic) outpatient clinics operate Monday through Saturday "
                    "from 08:00 IST to 20:00 IST. Patients may book one active slot per doctor at a time. "
                    "Rescheduling or cancellation is permitted up to 2 hours prior to the scheduled slot time "
                    "without administrative fee."
                ),
            ),
            (
                "POL-SYN-VIS-002",
                None,
                "Visiting Hours & Patient Attendant Guidelines (Synthetic)",
                "VISITING_HOURS",
                "SYNTH-SOP-VIS-v1",
                (
                    "General ward visiting hours are 16:00 IST to 19:00 IST daily. ICU visiting is restricted "
                    "to two brief windows: 11:00-11:30 IST and 17:00-17:30 IST, limited to one immediate "
                    "family attendant at a time."
                ),
            ),
            (
                "POL-SYN-EMG-003",
                None,
                "Emergency Triage & Non-Diagnostic Reception Boundary (Synthetic)",
                "EMERGENCY_PROTOCOL",
                "SYNTH-SOP-EMG-v1",
                (
                    "The CareLoop automated receptionist handles administrative scheduling and hospital FAQ "
                    "inquiries only. It never provides medical diagnosis or clinical advice. Callers reporting "
                    "chest pain, severe breathlessness, acute bleeding, loss of consciousness, or distress "
                    "must be directed immediately to emergency medical services (112 / hospital casualty desk)."
                ),
            ),
            (
                "FAQ-SYN-PREP-004",
                "CARDIO",
                "Cardiology Outpatient Consultation Preparation Guide (Synthetic)",
                "PREPARATION",
                "SYNTH-CARDIO-PREP-v1",
                (
                    "For Cardiology outpatient visits, patients are advised to arrive 15 minutes early at "
                    "Block B Floor 2 and bring prior ECG reports, discharge summaries, and a current list of "
                    "medications. Fasting is only required if specifically scheduled for a morning lipid profile."
                ),
            ),
            (
                "FAQ-SYN-BILL-005",
                None,
                "Outpatient Billing, Insurance Desk & Queue Tokens (Synthetic)",
                "BILLING",
                "SYNTH-SOP-BILL-v1",
                (
                    "Consultation fees may be settled at the ground-floor billing counter or via UPI at "
                    "check-in. Insurance pre-authorization inquiries are handled by the Billing Desk team "
                    "between 09:00 IST and 18:00 IST; complex claims are escalated to a named staff coordinator."
                ),
            ),
        ]

        doc_rows = [
            {
                "id": _seed_uuid(f"kdoc:{HOSPITAL_CODE}:{doc_code}:v1"),
                "hospital_id": hospital_id,
                "department_id": dept_map[dept_code] if dept_code else None,
                "doc_code": doc_code,
                "title": title,
                "category": category,
                "version": 1,
                "source_reference": source_ref,
                "approval_status": "APPROVED",
                "approved_by_staff_id": supervisor_id,
                "approved_at": now_ist,
                "content": content,
                "checksum_sha256": _sha256(content),
                "is_active": True,
            }
            for doc_code, dept_code, title, category, source_ref, content in docs_spec
        ]
        session.execute(
            pg_insert(KnowledgeDocument)
            .values(doc_rows)
            .on_conflict_do_nothing(
                index_elements=["hospital_id", "doc_code", "version"]
            )
        )
        doc_map = dict(
            session.execute(
                select(KnowledgeDocument.doc_code, KnowledgeDocument.id).where(
                    KnowledgeDocument.hospital_id == hospital_id,
                    KnowledgeDocument.version == 1,
                )
            ).all()
        )

        # Prepare chunk rows with embedding=None (embeddings generated in Phase 7)
        chunk_rows = [
            {
                "id": _seed_uuid(f"kchunk:{HOSPITAL_CODE}:{doc_code}:v1:0"),
                "hospital_id": hospital_id,
                "document_id": doc_map[doc_code],
                "chunk_index": 0,
                "chunk_text": content,
                "token_count": len(content.split()),
                "embedding": None,
                "embedding_model": None,
                "metadata_json": {
                    "doc_code": doc_code,
                    "category": category,
                    "source_reference": source_ref,
                    "synthetic": True,
                },
            }
            for doc_code, _, _, category, source_ref, content in docs_spec
        ]
        session.execute(
            pg_insert(KnowledgeChunk)
            .values(chunk_rows)
            .on_conflict_do_nothing(
                index_elements=["hospital_id", "document_id", "chunk_index"]
            )
        )

    # Read back authoritative counts from PostgreSQL
    return SeedSummary(
        hospital_id=str(hospital_id),
        hospitals=session.execute(
            select(func.count(Hospital.id)).where(Hospital.id == hospital_id)
        ).scalar_one(),
        departments=session.execute(
            select(func.count(Department.id)).where(Department.hospital_id == hospital_id)
        ).scalar_one(),
        doctors=session.execute(
            select(func.count(Doctor.id)).where(Doctor.hospital_id == hospital_id)
        ).scalar_one(),
        staff_profiles=session.execute(
            select(func.count(StaffProfile.id)).where(StaffProfile.hospital_id == hospital_id)
        ).scalar_one(),
        patients=session.execute(
            select(func.count(Patient.id)).where(Patient.hospital_id == hospital_id)
        ).scalar_one(),
        appointment_slots=session.execute(
            select(func.count(AppointmentSlot.id)).where(
                AppointmentSlot.hospital_id == hospital_id
            )
        ).scalar_one(),
        knowledge_documents=session.execute(
            select(func.count(KnowledgeDocument.id)).where(
                KnowledgeDocument.hospital_id == hospital_id
            )
        ).scalar_one(),
        knowledge_chunks=session.execute(
            select(func.count(KnowledgeChunk.id)).where(
                KnowledgeChunk.hospital_id == hospital_id
            )
        ).scalar_one(),
    )


def extend_synthetic_future_slots(
    session: Session,
    *,
    hospital_code: str = HOSPITAL_CODE,
    days_ahead: int = 3,
    anchor_date: date | None = None,
) -> int:
    """Non-destructively insert upcoming AVAILABLE slots for active synthetic doctors.

    Never deletes, truncates, or rewrites existing slots or appointments. Uses
    ON CONFLICT DO NOTHING against (hospital_id, doctor_id, slot_start).
    """
    if days_ahead < 1 or days_ahead > 14:
        raise ValueError("days_ahead must be between 1 and 14.")

    start_date = anchor_date or (datetime.now(IST).date() + timedelta(days=1))
    slot_times = [time(9, 30), time(10, 30), time(14, 0), time(15, 30)]

    with managed_transaction(session):
        hospital = session.execute(
            select(Hospital).where(
                Hospital.code == hospital_code,
                Hospital.is_synthetic.is_(True),
                Hospital.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if hospital is None:
            return 0

        doctor_rows_db = session.execute(
            select(
                Doctor.id,
                Doctor.employee_code,
                Doctor.department_id,
                Doctor.consultation_duration_minutes,
            ).where(
                Doctor.hospital_id == hospital.id,
                Doctor.is_active.is_(True),
            )
        ).all()

        slot_rows = []
        for doc_id, emp_code, dept_id, duration_mins in doctor_rows_db:
            for day_offset in range(days_ahead):
                slot_day = start_date + timedelta(days=day_offset)
                for start_t in slot_times:
                    slot_start = datetime.combine(slot_day, start_t, tzinfo=IST)
                    slot_end = slot_start + timedelta(minutes=duration_mins)
                    slot_rows.append(
                        {
                            "id": _seed_uuid(
                                f"slot:{hospital_code}:{emp_code}:{slot_start.isoformat()}"
                            ),
                            "hospital_id": hospital.id,
                            "department_id": dept_id,
                            "doctor_id": doc_id,
                            "slot_start": slot_start,
                            "slot_end": slot_end,
                            "status": "AVAILABLE",
                            "hold_expires_at": None,
                            "version": 1,
                        }
                    )

        if not slot_rows:
            return 0

        result = session.execute(
            pg_insert(AppointmentSlot)
            .values(slot_rows)
            .on_conflict_do_nothing(
                index_elements=["hospital_id", "doctor_id", "slot_start"]
            )
            .returning(AppointmentSlot.id)
        )
        return len(result.scalars().all())


def main() -> None:
    """CLI entrypoint for idempotent synthetic hospital seeding."""
    factory = get_session_factory()
    with factory() as session:
        summary = seed_synthetic_hospital(session)
    print("Synthetic hospital seed complete:")
    for key, val in summary.as_dict().items():
        print(f"  {key}: {val}")


if __name__ == "__main__":
    main()
