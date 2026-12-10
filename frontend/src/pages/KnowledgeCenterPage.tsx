import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AlertCircle, BookOpen, FileText, KeyRound, Search, UserCheck } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import type { KnowledgeDocumentSummary, KnowledgeQueryResponse } from "../types/api";

export function KnowledgeCenterPage() {
  const { session, client, setAuthModalOpen, handleApiError } = useAuth();
  const [docs, setDocs] = useState<KnowledgeDocumentSummary[]>([]);
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<KnowledgeQueryResponse | null>(null);
  const [loadingDocs, setLoadingDocs] = useState(false);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!session) {
      setDocs([]);
      return;
    }
    setLoadingDocs(true);
    client
      .listKnowledgeDocuments(true)
      .then((res) => setDocs(res.items))
      .catch((err) => setErrorMsg(handleApiError(err)))
      .finally(() => setLoadingDocs(false));
  }, [session, client, handleApiError]);

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!session) {
      setAuthModalOpen(true);
      return;
    }
    if (!question.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const resp = await client.queryKnowledge({ question: question.trim(), language: "en" });
      setResult(resp);
    } catch (err) {
      setResult(null);
      setErrorMsg(handleApiError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <section className="cl-dark-header">
        <div className="cl-container">
          <div className="cl-eyebrow">HOSPITAL KNOWLEDGE RAG</div>
          <h1 className="cl-editorial-h2" style={{ color: "#FFFFFF", maxWidth: "46rem" }}>
            Hospital Knowledge Center.
          </h1>
          <p style={{ maxWidth: "42rem", fontSize: "1.02rem", color: "var(--text-secondary-dark)", lineHeight: 1.65 }}>
            Answers are retrieved via 1536-dim pgvector similarity over approved NAVACARE-BLR-SYNTH documents. When evidence is unavailable, CareLoop avoids guessing and offers human staff assistance.
          </p>
        </div>
      </section>

      <section className="cl-section-offwhite cl-page-shell">
        <div className="cl-container">
          {!session && (
            <div className="cl-card" style={{ marginBottom: "1.5rem", display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap", borderColor: "var(--royal-blue)" }}>
              <div>
                <strong>Hospital Tenant Authentication Required</strong>
                <div style={{ fontSize: "0.87rem", color: "var(--text-slate)", marginTop: "0.2rem" }}>
                  Sign in with synthetic patient or staff credentials to query tenant-isolated hospital documents.
                </div>
              </div>
              <button type="button" className="btn btn-primary btn-sm" onClick={() => setAuthModalOpen(true)}>
                <KeyRound size={14} /> Synthetic Sign-In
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
            <div style={{ display: "grid", gap: "1.25rem", alignContent: "start" }}>
              <form className="cl-card" onSubmit={handleSearch} style={{ display: "grid", gap: "0.85rem" }}>
                <label style={{ fontWeight: 600, fontSize: "0.95rem" }}>
                  Ask a hospital policy, OPD timing, or document question
                  <div style={{ display: "flex", gap: "0.65rem", marginTop: "0.55rem", flexWrap: "wrap" }}>
                    <input
                      className="cl-input"
                      style={{ flex: "1 1 280px" }}
                      placeholder="e.g., What documents are needed for registration or ICU visiting hours?"
                      value={question}
                      onChange={(e) => setQuestion(e.target.value)}
                    />
                    <button type="submit" className="btn btn-primary" disabled={busy}>
                      <Search size={15} /> {busy ? "Searching..." : "Query Knowledge"}
                    </button>
                  </div>
                </label>

                <div style={{ display: "flex", gap: "0.45rem", flexWrap: "wrap" }}>
                  {[
                    "What are the ICU visiting hours?",
                    "What documents should patients bring for OPD registration?",
                    "What is the rescheduling and cancellation policy?",
                  ].map((sample) => (
                    <button
                      key={sample}
                      type="button"
                      className="btn btn-secondary btn-sm"
                      onClick={() => setQuestion(sample)}
                    >
                      {sample}
                    </button>
                  ))}
                </div>
              </form>

              {result && (
                <div className="cl-card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", flexWrap: "wrap", marginBottom: "0.85rem" }}>
                    <span className={`badge ${result.grounded && result.sources.length > 0 ? "badge-verified" : "badge-pending"}`}>
                      {result.grounded && result.sources.length > 0
                        ? "Grounded in Approved Policy"
                        : "Insufficient Evidence — Staff Assistance Recommended"}
                    </span>
                    <span className="mono" style={{ fontSize: "0.74rem", color: "var(--text-slate)" }}>
                      Embed: {result.embedding_latency_ms}ms · Retrieval: {result.retrieval_latency_ms}ms · Gen: {result.generation_latency_ms}ms
                    </span>
                  </div>

                  <p style={{ margin: "0 0 1rem", fontSize: "0.98rem", lineHeight: 1.65 }}>
                    {result.answer}
                  </p>

                  {result.sources.length > 0 ? (
                    <div style={{ display: "grid", gap: "0.6rem" }}>
                      <strong style={{ fontSize: "0.84rem" }}>Cited Knowledge Sources</strong>
                      {result.sources.map((src) => (
                        <div
                          key={src.chunk_id}
                          style={{
                            padding: "0.75rem 0.9rem",
                            borderRadius: "10px",
                            background: "var(--off-white)",
                            border: "1px solid var(--border-light)",
                            fontSize: "0.84rem",
                          }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem", marginBottom: "0.3rem" }}>
                            <strong style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem" }}>
                              <BookOpen size={14} color="#4355E9" /> {src.title}
                            </strong>
                            <span className="mono" style={{ fontSize: "0.74rem", color: "var(--royal-blue)" }}>
                              similarity {(src.similarity * 100).toFixed(1)}%
                            </span>
                          </div>
                          {src.excerpt && (
                            <p style={{ margin: "0 0 0.25rem", color: "var(--text-slate)", lineHeight: 1.5 }}>
                              {src.excerpt}
                            </p>
                          )}
                          <div className="mono" style={{ fontSize: "0.72rem", color: "var(--text-slate)" }}>
                            {src.doc_code} · {src.source_reference} · {src.category} · v{src.version}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div style={{ padding: "0.85rem", borderRadius: "10px", background: "var(--status-pending-bg)", border: "1px solid var(--status-pending-border)", display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.75rem" }}>
                      <span style={{ fontSize: "0.86rem" }}>
                        No approved hospital policy matched cleanly. Connect with a human coordinator instead of guessing.
                      </span>
                      <Link to="/receptionist" className="btn btn-primary btn-sm">
                        <UserCheck size={14} /> Open Receptionist Handoff
                      </Link>
                    </div>
                  )}
                </div>
              )}
            </div>

            <aside className="cl-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.85rem" }}>
                <strong style={{ display: "inline-flex", alignItems: "center", gap: "0.45rem" }}>
                  <FileText size={16} color="#4355E9" /> Approved Documents
                </strong>
                <span className="badge badge-blue">{docs.length}</span>
              </div>
              {loadingDocs ? (
                <p style={{ fontSize: "0.86rem", color: "var(--text-slate)" }}>Loading approved documents...</p>
              ) : docs.length === 0 ? (
                <p style={{ fontSize: "0.86rem", color: "var(--text-slate)", lineHeight: 1.55 }}>
                  Sign in to inspect the synthetic approved knowledge catalog indexed for NAVACARE-BLR-SYNTH.
                </p>
              ) : (
                <div style={{ display: "grid", gap: "0.6rem" }}>
                  {docs.map((doc) => (
                    <div
                      key={doc.id}
                      style={{
                        padding: "0.75rem",
                        borderRadius: "10px",
                        background: "var(--off-white)",
                        border: "1px solid var(--border-light)",
                      }}
                    >
                      <div style={{ fontWeight: 600, fontSize: "0.88rem" }}>{doc.title}</div>
                      <div className="mono" style={{ fontSize: "0.72rem", color: "var(--text-slate)", marginTop: "0.25rem" }}>
                        {doc.doc_code} · v{doc.version} · {doc.embedded_chunk_count}/{doc.chunk_count} embedded
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </aside>
          </div>
        </div>
      </section>
    </div>
  );
}
