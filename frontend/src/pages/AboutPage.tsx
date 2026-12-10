import { Link } from "react-router-dom";
import { ArrowRight, CheckCircle2, Lock, ShieldAlert, ShieldCheck } from "lucide-react";

export function AboutPage() {
  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">ABOUT CARELOOP AI</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF", maxWidth: "46rem" }}>
            Software engineered around the moments where healthcare automation normally fails.
          </h1>
          <p style={{ maxWidth: "44rem", fontSize: "1.05rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            No promise without proof. No handoff without an owner. Built as an autonomous hospital receptionist prototype inside a synthetic clinical sandbox.
          </p>
        </div>
      </section>

      <section className="cl-section-light">
        <div className="cl-container">
          <div className="cl-editorial-split" style={{ marginBottom: "4rem" }}>
            <div>
              <div className="cl-eyebrow cl-eyebrow--light">PROBLEM & SOLUTION</div>
              <h2 className="cl-editorial-h2">Why reliable hospital transactions matter.</h2>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                When patients phone a hospital desk with symptoms, questions, or appointment changes,
                generic LLM chatbots hallucinate hours, forget pending requests when a network socket
                closes, or fail to notify a human owner during emergencies.
              </p>
              <p style={{ fontSize: "0.98rem", lineHeight: 1.7, color: "var(--text-slate)" }}>
                CareLoop AI pairs GPT-5 Nano conversation control and Smallest.ai multilingual voice
                with strict PostgreSQL transactional proof (TX0–TX2), pgvector hospital knowledge
                grounding, and persisted SLA handoffs.
              </p>
              <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", marginTop: "1.25rem" }}>
                <Link to="/receptionist" className="btn btn-primary">
                  Open Voice Receptionist <ArrowRight size={15} />
                </Link>
                <Link to="/lab" className="btn btn-secondary">
                  Inspect Fault Verification
                </Link>
              </div>
            </div>
            <div className="cl-photo-frame">
              <img src="/images/hospital-architecture.webp" alt="Modern sunlit Indian hospital courtyard architecture" />
            </div>
          </div>

          <div className="grid-3col">
            <div className="cl-card">
              <ShieldAlert size={20} color="#DC2626" />
              <h3 style={{ margin: "0.75rem 0 0.45rem", fontSize: "1.08rem" }}>Clinical Safety Boundary</h3>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.6 }}>
                CareLoop never diagnoses illness, prescribes medicine, or dispatches ambulances autonomously. Urgent keywords trigger explicit emergency instructions and high-priority triage queues.
              </p>
            </div>
            <div className="cl-card">
              <ShieldCheck size={20} color="#4355E9" />
              <h3 style={{ margin: "0.75rem 0 0.45rem", fontSize: "1.08rem" }}>Software Representation Notice</h3>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.6 }}>
                Visual illustrations represent software capabilities rather than manufactured physical medical hardware. All telemetry displays live database and provider behavior.
              </p>
            </div>
            <div className="cl-card">
              <Lock size={20} color="#15803D" />
              <h3 style={{ margin: "0.75rem 0 0.45rem", fontSize: "1.08rem" }}>Synthetic Demonstration Scope</h3>
              <p style={{ margin: 0, fontSize: "0.88rem", color: "var(--text-slate)", lineHeight: 1.6 }}>
                Uses synthetic hospital records under <span className="mono">NAVACARE-BLR-SYNTH</span>. Production OIDC/JWT and live clinical EHR interfaces remain separate from this demonstration build.
              </p>
            </div>
          </div>

          <div className="cl-card" style={{ marginTop: "2rem", background: "var(--off-white)", display: "flex", gap: "0.75rem", alignItems: "center" }}>
            <CheckCircle2 size={18} color="#15803D" style={{ flexShrink: 0 }} />
            <span style={{ fontSize: "0.88rem", color: "var(--text-slate)" }}>
              No invented uptime figures, customer testimonials, or unverified claims appear on any CareLoop screen.
            </span>
          </div>
        </div>
      </section>
    </div>
  );
}
