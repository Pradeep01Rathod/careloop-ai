import { Link } from "react-router-dom";
import { ArrowUpRight, Mic } from "lucide-react";

export function CareLoopMark({ size = 28 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 36 24"
      fill="none"
      aria-hidden="true"
    >
      <path
        d="M10.5 19.5C6.35786 19.5 3 16.1421 3 12C3 7.85786 6.35786 4.5 10.5 4.5C15.1 4.5 17.5 10.2 19.8 14.1C21.6 17.1 23.4 19.5 26.5 19.5C30.0899 19.5 33 16.5899 33 13C33 9.41015 30.0899 6.5 26.5 6.5C23.6 6.5 21.8 8.4 20.4 10.6"
        stroke="currentColor"
        strokeWidth="2.4"
        strokeLinecap="round"
      />
      <circle cx="26.5" cy="13" r="2.2" fill="#4355E9" />
    </svg>
  );
}

export function FloatingTalkControl() {
  return (
    <>
      <Link
        to="/receptionist"
        className="cl-edge-cta"
        aria-label="Talk to CareLoop Voice Receptionist"
      >
        <Mic size={15} />
        <span>Talk to CareLoop</span>
      </Link>
      <Link
        to="/receptionist"
        className="cl-mobile-fab"
        aria-label="Talk to CareLoop Voice Receptionist"
      >
        <Mic size={16} />
        <span>Talk to CareLoop</span>
      </Link>
    </>
  );
}

export function CareLoopFooter() {
  return (
    <footer className="cl-footer">
      <div className="cl-container">
        <div className="cl-footer-grid">
          <div>
            <Link to="/" className="cl-brand" style={{ color: "#F8FAFC" }}>
              <CareLoopMark size={30} />
              <span>CareLoop AI</span>
            </Link>
            <p style={{ marginTop: "0.9rem", fontSize: "0.88rem", lineHeight: 1.65, maxWidth: "24rem" }}>
              No promise without proof. No handoff without an owner. Autonomous hospital
              reception software backed by transactional PostgreSQL verification and
              accountable clinical handoffs.
            </p>
            <p className="mono" style={{ fontSize: "0.73rem", color: "#8E96A8", marginTop: "1rem" }}>
              Software platform · Synthetic hospital demonstration environment (NAVACARE-BLR-SYNTH).
            </p>
          </div>

          <div>
            <div style={{ fontSize: "0.75rem", fontWeight: 600, letterSpacing: "0.1em", textTransform: "uppercase", color: "#F8FAFC", marginBottom: "0.9rem" }}>
              Product
            </div>
            <div style={{ display: "grid", gap: "0.55rem", fontSize: "0.88rem" }}>
              <Link to="/features">Core Features</Link>
              <Link to="/how-it-works">How CareLoop Works</Link>
              <Link to="/receptionist">Voice Receptionist</Link>
              <Link to="/booking">Appointment Booking</Link>
              <Link to="/knowledge">Hospital Knowledge</Link>
            </div>
          </div>

          <div>
            <div style={{ fontSize: "0.75rem", fontWeight: 600, letterSpacing: "0.1em", textTransform: "uppercase", color: "#F8FAFC", marginBottom: "0.9rem" }}>
              Reliability
            </div>
            <div style={{ display: "grid", gap: "0.55rem", fontSize: "0.88rem" }}>
              <Link to="/ledger">Recovery Ledger</Link>
              <Link to="/lab">Reliability Lab</Link>
              <Link to="/confirmation">Verify Confirmation</Link>
              <Link to="/about">About & Safety</Link>
            </div>
          </div>

          <div>
            <div style={{ fontSize: "0.75rem", fontWeight: 600, letterSpacing: "0.1em", textTransform: "uppercase", color: "#F8FAFC", marginBottom: "0.9rem" }}>
              Operations
            </div>
            <p style={{ margin: "0 0 0.85rem", fontSize: "0.86rem", lineHeight: 1.55 }}>
              Hospital teams can acknowledge escalated cases, inspect recovery ledgers,
              and enforce acknowledgement deadlines.
            </p>
            <Link to="/staff" className="btn btn-outline-dark btn-sm">
              Staff Portal <ArrowUpRight size={14} />
            </Link>
          </div>
        </div>

        <div
          style={{
            marginTop: "2.75rem",
            paddingTop: "1.4rem",
            borderTop: "1px solid rgba(248, 250, 252, 0.1)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: "0.75rem",
            fontSize: "0.78rem",
            color: "#8E96A8",
          }}
        >
          <span>CareLoop AI · Autonomous Hospital Receptionist Architecture</span>
          <span>Synthetic data only · No real patient PHI or clinical diagnosis</span>
        </div>
      </div>
    </footer>
  );
}
