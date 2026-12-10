import { useState } from "react";
import { KeyRound, ShieldAlert, X } from "lucide-react";
import { useAuth } from "../context/AuthContext";

export function AuthModal() {
  const {
    authModalOpen,
    setAuthModalOpen,
    supabaseAuthConfigured,
    signInWithSupabasePassword,
    signInWithDemoCredentials,
    signInWithBearerToken,
  } = useAuth();

  const [mode, setMode] = useState<"supabase" | "bootstrap" | "token">(
    supabaseAuthConfigured ? "supabase" : "bootstrap"
  );
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [actorType, setActorType] = useState<"PATIENT" | "STAFF">("PATIENT");
  const [hospitalCode, setHospitalCode] = useState("NAVACARE-BLR-SYNTH");
  const [staffCode, setStaffCode] = useState("STF-SYN-001");
  const [mrn, setMrn] = useState("MRN-SYN-1001");
  const [phone, setPhone] = useState("+91-90000-10001");
  const [bootstrapKey, setBootstrapKey] = useState("");
  const [bearerToken, setBearerToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!authModalOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    if (mode === "supabase") {
      if (!email.trim() || !password) {
        setError("Enter your synthetic user email and password.");
        return;
      }
      setBusy(true);
      try {
        await signInWithSupabasePassword(email, password);
        setPassword("");
      } catch (err) {
        setError(err instanceof Error ? err.message : "Supabase sign-in failed.");
      } finally {
        setBusy(false);
      }
      return;
    }

    if (mode === "token") {
      if (!bearerToken.trim()) {
        setError("Paste a valid bearer token.");
        return;
      }
      setBusy(true);
      try {
        await signInWithBearerToken(bearerToken, "Manual Bearer Token");
        setBearerToken("");
      } catch (err) {
        setError(err instanceof Error ? err.message : "Bearer token verification failed.");
      } finally {
        setBusy(false);
      }
      return;
    }

    if (!bootstrapKey.trim()) {
      setError("Enter the local development demo bootstrap key.");
      return;
    }
    setBusy(true);
    try {
      const label =
        actorType === "STAFF" ? `Staff (${staffCode})` : `Patient (${mrn})`;
      await signInWithDemoCredentials(
        actorType === "STAFF"
          ? {
              hospital_code: hospitalCode.trim(),
              actor_type: "STAFF",
              staff_code: staffCode.trim(),
            }
          : {
              hospital_code: hospitalCode.trim(),
              actor_type: "PATIENT",
              mrn: mrn.trim(),
              phone: phone.trim(),
            },
        bootstrapKey.trim(),
        label
      );
      setBootstrapKey("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="CareLoop Authentication">
      <div className="modal-panel">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.75rem" }}>
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
            <KeyRound size={18} color="#4355E9" />
            <h2 style={{ margin: 0, fontSize: "1.1rem" }}>
              {mode === "supabase" ? "Supabase Synthetic Sign-In" : "Synthetic Demo Sign-In"}
            </h2>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setAuthModalOpen(false)}
            aria-label="Close sign in dialog"
          >
            <X size={15} />
          </button>
        </div>

        <div
          style={{
            background: "#F3F5FB",
            border: "1px solid #DCE2EE",
            borderRadius: "10px",
            padding: "0.7rem 0.85rem",
            fontSize: "0.8rem",
            color: "#475467",
            marginBottom: "1rem",
            display: "flex",
            gap: "0.5rem",
          }}
        >
          <ShieldAlert size={16} style={{ flexShrink: 0, marginTop: "2px" }} />
          <span>
            {mode === "supabase"
              ? "Sign in with a restricted synthetic Supabase Auth account. Roles and hospital scope are enforced server-side in PostgreSQL."
              : "Development/test synthetic authentication only. Production enforces verified Supabase Auth JWTs; secrets are never stored in frontend source."}
          </span>
        </div>

        <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap", marginBottom: "1rem" }}>
          <button
            type="button"
            className={`btn btn-sm ${mode === "supabase" ? "btn-primary" : "btn-secondary"}`}
            onClick={() => {
              setMode("supabase");
              setError(null);
            }}
          >
            Email &amp; Password
          </button>
          <button
            type="button"
            className={`btn btn-sm ${mode === "bootstrap" ? "btn-primary" : "btn-secondary"}`}
            onClick={() => {
              setMode("bootstrap");
              setError(null);
            }}
          >
            Demo Bootstrap Login
          </button>
          <button
            type="button"
            className={`btn btn-sm ${mode === "token" ? "btn-primary" : "btn-secondary"}`}
            onClick={() => {
              setMode("token");
              setError(null);
            }}
          >
            Paste Bearer Token
          </button>
        </div>

        <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
          {mode === "supabase" ? (
            <>
              {!supabaseAuthConfigured && (
                <div className="badge badge-urgent" style={{ borderRadius: "8px", padding: "0.5rem 0.7rem" }}>
                  Supabase Auth environment variables (VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY) are not configured in this build.
                </div>
              )}
              <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                Synthetic Account Email
                <input
                  type="email"
                  autoComplete="username"
                  className="cl-input"
                  style={{ width: "100%", marginTop: "0.25rem" }}
                  placeholder="coordinator.synth@navacare.example"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </label>
              <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                Password
                <input
                  type="password"
                  autoComplete="current-password"
                  className="cl-input"
                  style={{ width: "100%", marginTop: "0.25rem" }}
                  placeholder="Enter synthetic user password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                />
              </label>
            </>
          ) : mode === "bootstrap" ? (
            <>
              <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                Role Scope
                <select
                  className="cl-input"
                  style={{ width: "100%", marginTop: "0.25rem" }}
                  value={actorType}
                  onChange={(e) => setActorType(e.target.value as "PATIENT" | "STAFF")}
                >
                  <option value="PATIENT">Synthetic Patient (Self-Scoped)</option>
                  <option value="STAFF">Synthetic Hospital Staff (Command Center)</option>
                </select>
              </label>

              <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                Hospital Code
                <input
                  className="cl-input"
                  style={{ width: "100%", marginTop: "0.25rem" }}
                  value={hospitalCode}
                  onChange={(e) => setHospitalCode(e.target.value)}
                />
              </label>

              {actorType === "STAFF" ? (
                <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                  Synthetic Staff Code
                  <select
                    className="cl-input"
                    style={{ width: "100%", marginTop: "0.25rem" }}
                    value={staffCode}
                    onChange={(e) => setStaffCode(e.target.value)}
                  >
                    <option value="STF-SYN-001">STF-SYN-001 — Lakshmi Narayan (RECEPTIONIST)</option>
                    <option value="STF-SYN-002">STF-SYN-002 — Arjun Verma (COORDINATOR)</option>
                    <option value="STF-SYN-003">STF-SYN-003 — Deepa Thomas (NURSE_TRIAGE)</option>
                    <option value="STF-SYN-004">STF-SYN-004 — Rajeshwari Gowda (SUPERVISOR)</option>
                  </select>
                </label>
              ) : (
                <>
                  <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                    Synthetic Patient MRN
                    <input
                      className="cl-input"
                      style={{ width: "100%", marginTop: "0.25rem" }}
                      value={mrn}
                      onChange={(e) => setMrn(e.target.value)}
                    />
                  </label>
                  <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                    Registered Phone
                    <input
                      className="cl-input"
                      style={{ width: "100%", marginTop: "0.25rem" }}
                      value={phone}
                      onChange={(e) => setPhone(e.target.value)}
                    />
                  </label>
                </>
              )}

              <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
                Local Dev Bootstrap Key (<span className="mono">X-Demo-Bootstrap-Key</span>)
                <input
                  type="password"
                  className="cl-input"
                  style={{ width: "100%", marginTop: "0.25rem" }}
                  placeholder="Enter DEMO_AUTH_BOOTSTRAP_KEY"
                  value={bootstrapKey}
                  onChange={(e) => setBootstrapKey(e.target.value)}
                />
              </label>
            </>
          ) : (
            <label style={{ fontSize: "0.83rem", fontWeight: 600 }}>
              Bearer Token (<span className="mono">Supabase JWT or demo_v1...</span>)
              <textarea
                rows={4}
                className="cl-input mono"
                style={{ width: "100%", marginTop: "0.25rem", fontSize: "0.78rem" }}
                placeholder="eyJ... or demo_v1...."
                value={bearerToken}
                onChange={(e) => setBearerToken(e.target.value)}
              />
            </label>
          )}

          {error && (
            <div className="badge badge-urgent" style={{ borderRadius: "8px", padding: "0.5rem 0.7rem" }}>
              {error}
            </div>
          )}

          <div style={{ display: "flex", justifyContent: "flex-end", gap: "0.5rem", marginTop: "0.35rem" }}>
            <button type="button" className="btn btn-secondary" onClick={() => setAuthModalOpen(false)}>
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={busy || (mode === "supabase" && !supabaseAuthConfigured)}
            >
              {busy ? "Verifying..." : "Sign In"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
