import { Link } from "react-router-dom";
import { ArrowRight, ArrowUpRight, Layers, ShieldCheck, Users } from "lucide-react";

export function CoreFeaturesPage() {
  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">CORE INNOVATIONS</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF", maxWidth: "46rem" }}>
            Three architectural guarantees designed for clinical front-desk reliability.
          </h1>
          <p style={{ maxWidth: "42rem", fontSize: "1.05rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            Verified Commit, Recovery Ledger, and Accountable Human Handoff operate directly over PostgreSQL transactional evidence.
          </p>
        </div>
      </section>

      <section className="cl-section-light">
        <div className="cl-container" style={{ display: "grid", gap: "4.5rem" }}>
          <div className="cl-editorial-split">
            <div className="cl-photo-frame cl-photo-frame--dark">
              <img src="/images/careloop-verified-commit.webp" alt="Verified Commit architectural shield" />
            </div>
            <div>
              <div className="cl-pillar-icon" style={{ marginBottom: "0.85rem" }}>
                <ShieldCheck size={20} />
              </div>
              <h2 className="cl-editorial-h2" style={{ marginTop: 0 }}>Verified Commit</h2>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                Hospital actions use three distinct durability boundaries: TX0 persists intent
                with an idempotency key; TX1 executes row-locked slot mutations; TX2 opens a fresh
                read-back transaction to prove the row committed before confirmation leaves the API.
              </p>
              <Link to="/booking" className="btn btn-primary" style={{ marginTop: "0.75rem" }}>
                Test Verified Slot Booking <ArrowRight size={15} />
              </Link>
            </div>
          </div>

          <div className="cl-editorial-split">
            <div>
              <div className="cl-pillar-icon" style={{ marginBottom: "0.85rem" }}>
                <Layers size={20} />
              </div>
              <h2 className="cl-editorial-h2" style={{ marginTop: 0 }}>Recovery Ledger</h2>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                Post-commit network drops turn lesser bots into duplicate-booking hazards.
                CareLoop stores every state transition in PostgreSQL and reconciles interrupted
                executions using <span className="mono">SELECT ... FOR UPDATE SKIP LOCKED</span> and
                monotonic attempt fencing.
              </p>
              <Link to="/ledger" className="btn btn-secondary" style={{ marginTop: "0.75rem" }}>
                Open Recovery Ledger Inspector <ArrowRight size={15} />
              </Link>
            </div>
            <div className="cl-photo-frame cl-photo-frame--dark">
              <img src="/images/careloop-recovery-ledger.webp" alt="Recovery Ledger continuous loop illustration" />
            </div>
          </div>

          <div className="cl-editorial-split">
            <div className="cl-photo-frame">
              <img src="/images/healthcare-coordinator.webp" alt="Hospital staff coordinator reviewing handoff desk" />
            </div>
            <div>
              <div className="cl-pillar-icon" style={{ marginBottom: "0.85rem" }}>
                <Users size={20} />
              </div>
              <h2 className="cl-editorial-h2" style={{ marginTop: 0 }}>Accountable Human Handoff</h2>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                When a patient expresses urgent symptoms, encounters unresolvable transaction
                failures, or asks unsupported clinical policy questions, CareLoop creates a durable
                HandoffTask tied to a specific hospital coordinator and supervisor SLA escalation timer.
              </p>
              <Link to="/staff" className="btn btn-primary" style={{ marginTop: "0.75rem" }}>
                Open Staff Command Center <ArrowUpRight size={15} />
              </Link>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
