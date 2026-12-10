import { useState } from "react";
import { BrowserRouter, Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { ArrowUpRight, KeyRound, LogOut, Menu, X } from "lucide-react";
import { AuthModal } from "./components/AuthModal";
import {
  CareLoopFooter,
  CareLoopMark,
  FloatingTalkControl,
} from "./components/CareLoopBrand";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { AboutPage } from "./pages/AboutPage";
import { AppointmentBookingPage } from "./pages/AppointmentBookingPage";
import { AppointmentConfirmationPage } from "./pages/AppointmentConfirmationPage";
import { CoreFeaturesPage } from "./pages/CoreFeaturesPage";
import { HowItWorksPage } from "./pages/HowItWorksPage";
import { KnowledgeCenterPage } from "./pages/KnowledgeCenterPage";
import { LandingPage } from "./pages/LandingPage";
import { PatientReceptionistPage } from "./pages/PatientReceptionistPage";
import { RecoveryLedgerPage } from "./pages/RecoveryLedgerPage";
import { ReliabilityLabPage } from "./pages/ReliabilityLabPage";
import { StaffCommandCenterPage } from "./pages/StaffCommandCenterPage";

function AppShell() {
  const { pathname } = useLocation();
  const [mobileOpen, setMobileOpen] = useState(false);
  const {
    session,
    setAuthModalOpen,
    signOut,
    sessionError,
    clearSessionError,
    supabaseAuthConfigured,
  } = useAuth();

  const isStaffSurface = pathname.startsWith("/staff");

  return (
    <div style={{ minHeight: "100vh", display: "flex", flexDirection: "column" }}>
      <header className="cl-navbar cl-navbar--dark">
        <div className="cl-navbar-inner">
          <Link to="/" className="cl-brand" onClick={() => setMobileOpen(false)}>
            <CareLoopMark size={30} />
            <span>CareLoop AI</span>
          </Link>

          <nav className="cl-nav-center" aria-label="Primary navigation">
            <NavLink to="/" end className="cl-nav-item">
              Home
            </NavLink>
            <NavLink to="/features" className="cl-nav-item">
              Features
            </NavLink>
            <NavLink to="/how-it-works" className="cl-nav-item">
              How it works
            </NavLink>
            <NavLink to="/lab" className="cl-nav-item">
              Reliability Lab
            </NavLink>
            <NavLink to="/about" className="cl-nav-item">
              About
            </NavLink>
          </nav>

          <div className="cl-nav-right">
            {session ? (
              <button
                type="button"
                className="btn btn-outline-dark btn-sm"
                onClick={() => signOut()}
                title={`Signed in as ${session.label}`}
              >
                <LogOut size={13} />
                <span className="cl-pill-portal-text">{session.actorType} · Sign Out</span>
              </button>
            ) : (
              <button
                type="button"
                className="btn btn-outline-dark btn-sm"
                onClick={() => setAuthModalOpen(true)}
                aria-label={supabaseAuthConfigured ? "Sign In" : "Synthetic Demo Sign In"}
              >
                <KeyRound size={13} />
                <span className="cl-pill-portal-text">
                  {supabaseAuthConfigured ? "Sign In" : "Demo Sign-In"}
                </span>
              </button>
            )}

            <Link to="/staff" className="cl-pill-portal" onClick={() => setMobileOpen(false)}>
              <span>Staff Portal</span>
              <ArrowUpRight size={14} />
            </Link>

            <button
              type="button"
              className="cl-mobile-menu-btn"
              aria-label="Toggle navigation menu"
              onClick={() => setMobileOpen((prev) => !prev)}
            >
              {mobileOpen ? <X size={18} /> : <Menu size={18} />}
            </button>
          </div>
        </div>
      </header>

      {mobileOpen && (
        <div className="cl-mobile-drawer">
          <NavLink to="/" end onClick={() => setMobileOpen(false)}>Home</NavLink>
          <NavLink to="/features" onClick={() => setMobileOpen(false)}>Features</NavLink>
          <NavLink to="/how-it-works" onClick={() => setMobileOpen(false)}>How it works</NavLink>
          <NavLink to="/receptionist" onClick={() => setMobileOpen(false)}>Voice Receptionist</NavLink>
          <NavLink to="/booking" onClick={() => setMobileOpen(false)}>Appointment Booking</NavLink>
          <NavLink to="/knowledge" onClick={() => setMobileOpen(false)}>Hospital Knowledge</NavLink>
          <NavLink to="/ledger" onClick={() => setMobileOpen(false)}>Recovery Ledger</NavLink>
          <NavLink to="/lab" onClick={() => setMobileOpen(false)}>Reliability Lab</NavLink>
          <NavLink to="/about" onClick={() => setMobileOpen(false)}>About</NavLink>
          <NavLink to="/staff" onClick={() => setMobileOpen(false)}>Staff Portal</NavLink>
        </div>
      )}

      {sessionError && (
        <div
          style={{
            background: "#FEF2F2",
            color: "#991B1B",
            borderBottom: "1px solid #FECACA",
            padding: "0.6rem var(--gutter)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "0.75rem",
            fontSize: "0.84rem",
          }}
        >
          <span>{sessionError}</span>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={clearSessionError}
          >
            Dismiss
          </button>
        </div>
      )}

      <main style={{ flex: 1 }}>
        <Routes>
          <Route path="/" element={<LandingPage />} />
          <Route path="/how-it-works" element={<HowItWorksPage />} />
          <Route path="/features" element={<CoreFeaturesPage />} />
          <Route path="/receptionist" element={<PatientReceptionistPage />} />
          <Route path="/booking" element={<AppointmentBookingPage />} />
          <Route path="/confirmation" element={<AppointmentConfirmationPage />} />
          <Route path="/knowledge" element={<KnowledgeCenterPage />} />
          <Route path="/staff" element={<StaffCommandCenterPage />} />
          <Route path="/ledger" element={<RecoveryLedgerPage />} />
          <Route path="/lab" element={<ReliabilityLabPage />} />
          <Route path="/about" element={<AboutPage />} />
        </Routes>
      </main>

      {!isStaffSurface && !pathname.startsWith("/receptionist") && <FloatingTalkControl />}
      {!isStaffSurface && <CareLoopFooter />}
      <AuthModal />
    </div>
  );
}

export function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <AppShell />
      </BrowserRouter>
    </AuthProvider>
  );
}

export default App;
