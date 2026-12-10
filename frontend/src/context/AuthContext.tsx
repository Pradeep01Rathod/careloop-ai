import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { CareLoopApiClient } from "../api/client";
import type { DemoTokenRequest, DemoTokenResponse } from "../types/api";

export interface SessionInfo {
  token: string;
  actorType: "STAFF" | "PATIENT";
  actorId: string;
  hospitalId: string;
  role: string;
  label: string;
  expiresAtMs: number;
  authMode?: "synthetic_demo" | "supabase_jwt";
}

interface AuthContextValue {
  session: SessionInfo | null;
  client: CareLoopApiClient;
  authModalOpen: boolean;
  setAuthModalOpen: (open: boolean) => void;
  sessionError: string | null;
  clearSessionError: () => void;
  supabaseAuthConfigured: boolean;
  signInWithSupabasePassword: (email: string, password: string) => Promise<void>;
  signInWithDemoCredentials: (
    payload: DemoTokenRequest,
    bootstrapKey: string,
    label: string
  ) => Promise<void>;
  signInWithBearerToken: (token: string, label?: string) => Promise<void>;
  signOut: (reason?: string) => void;
  handleApiError: (err: unknown) => string;
}

const STORAGE_KEY = "careloop_demo_session_v1";
const SUPABASE_URL = String(import.meta.env.VITE_SUPABASE_URL ?? "").trim().replace(/\/$/, "");
const SUPABASE_ANON_KEY = String(import.meta.env.VITE_SUPABASE_ANON_KEY ?? "").trim();

const AuthContext = createContext<AuthContextValue | null>(null);

function loadStoredSession(): SessionInfo | null {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as SessionInfo;
    if (!parsed.token || parsed.expiresAtMs <= Date.now()) {
      sessionStorage.removeItem(STORAGE_KEY);
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

function decodeTokenExpMs(token: string): number {
  try {
    const parts = token.split(".");
    if (parts.length !== 3) return Date.now() + 3600_000;
    const b64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = b64 + "=".repeat((4 - (b64.length % 4)) % 4);
    const payload = JSON.parse(atob(padded)) as Record<string, unknown>;
    return typeof payload.exp === "number" ? payload.exp * 1000 : Date.now() + 3600_000;
  } catch {
    return Date.now() + 3600_000;
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<SessionInfo | null>(() => loadStoredSession());
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [sessionError, setSessionError] = useState<string | null>(null);

  const supabaseAuthConfigured = Boolean(SUPABASE_URL && SUPABASE_ANON_KEY);

  const client = useMemo(() => {
    const c = new CareLoopApiClient();
    c.setToken(session?.token ?? null);
    return c;
  }, [session?.token]);

  useEffect(() => {
    if (!session) return;
    const remaining = session.expiresAtMs - Date.now();
    if (remaining <= 0) {
      setSession(null);
      sessionStorage.removeItem(STORAGE_KEY);
      setSessionError("Your session expired. Please sign in again.");
      return;
    }
    const timer = window.setTimeout(() => {
      setSession(null);
      sessionStorage.removeItem(STORAGE_KEY);
      setSessionError("Your session expired. Please sign in again.");
    }, Math.min(remaining, 2147483647));
    return () => window.clearTimeout(timer);
  }, [session]);

  const signOut = useCallback(
    (reason?: string) => {
      if (session?.authMode === "supabase_jwt" && supabaseAuthConfigured) {
        void fetch(`${SUPABASE_URL}/auth/v1/logout`, {
          method: "POST",
          headers: {
            apikey: SUPABASE_ANON_KEY,
            Authorization: `Bearer ${session.token}`,
          },
        }).catch(() => undefined);
      }
      setSession(null);
      sessionStorage.removeItem(STORAGE_KEY);
      if (reason) setSessionError(reason);
    },
    [session, supabaseAuthConfigured]
  );

  const signInWithSupabasePassword = useCallback(
    async (email: string, password: string) => {
      if (!supabaseAuthConfigured) {
        throw new Error(
          "Supabase Auth is not configured (VITE_SUPABASE_URL / VITE_SUPABASE_ANON_KEY missing)."
        );
      }
      const cleanedEmail = email.trim();
      if (!cleanedEmail || !password) {
        throw new Error("Email and password are required.");
      }

      const authRes = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=password`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          apikey: SUPABASE_ANON_KEY,
        },
        body: JSON.stringify({
          email: cleanedEmail,
          password,
        }),
      });

      const authBody = (await authRes.json().catch(() => ({}))) as Record<string, unknown>;
      if (!authRes.ok || typeof authBody.access_token !== "string") {
        const msg =
          (typeof authBody.error_description === "string" && authBody.error_description) ||
          (typeof authBody.msg === "string" && authBody.msg) ||
          (typeof authBody.error === "string" && authBody.error) ||
          "Invalid Supabase email or password.";
        throw new Error(msg);
      }

      const accessToken = authBody.access_token;
      const expiresIn =
        typeof authBody.expires_in === "number" && authBody.expires_in > 0
          ? authBody.expires_in
          : 3600;

      // Verify JWT and resolve authoritative role/hospital strictly from CareLoop backend
      const verifyClient = new CareLoopApiClient();
      verifyClient.setToken(accessToken);
      const me = await verifyClient.getAuthMe();

      const next: SessionInfo = {
        token: accessToken,
        actorType: me.actor_type,
        actorId: me.actor_id,
        hospitalId: me.hospital_id,
        role: me.role,
        label: `${me.role} (${cleanedEmail})`,
        expiresAtMs: Date.now() + expiresIn * 1000,
        authMode: me.auth_mode,
      };
      setSession(next);
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      setSessionError(null);
      setAuthModalOpen(false);
    },
    [supabaseAuthConfigured]
  );

  const signInWithDemoCredentials = useCallback(
    async (payload: DemoTokenRequest, bootstrapKey: string, label: string) => {
      const tempClient = new CareLoopApiClient();
      const res: DemoTokenResponse = await tempClient.issueDemoToken(
        payload,
        bootstrapKey
      );
      const next: SessionInfo = {
        token: res.access_token,
        actorType: res.actor_type,
        actorId: res.actor_id,
        hospitalId: res.hospital_id,
        role: res.role,
        label,
        expiresAtMs: Date.now() + res.expires_in_seconds * 1000,
        authMode: "synthetic_demo",
      };
      setSession(next);
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      setSessionError(null);
      setAuthModalOpen(false);
    },
    []
  );

  const signInWithBearerToken = useCallback(
    async (rawToken: string, label = "Bearer Session") => {
      const token = rawToken.trim();
      const verifyClient = new CareLoopApiClient();
      verifyClient.setToken(token);
      const me = await verifyClient.getAuthMe();

      const next: SessionInfo = {
        token,
        actorType: me.actor_type,
        actorId: me.actor_id,
        hospitalId: me.hospital_id,
        role: me.role,
        label: `${me.role} (${label})`,
        expiresAtMs: decodeTokenExpMs(token),
        authMode: me.auth_mode,
      };
      setSession(next);
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify(next));
      setSessionError(null);
      setAuthModalOpen(false);
    },
    []
  );

  const handleApiError = useCallback(
    (err: unknown): string => {
      if (err && typeof err === "object" && "status" in err) {
        const status = Number((err as { status: number }).status);
        const msg = err instanceof Error ? err.message : "Request failed";
        if (status === 401) {
          signOut("Session unauthenticated or expired (HTTP 401). Please sign in.");
          setAuthModalOpen(true);
          return "Authentication required (HTTP 401). Please sign in.";
        }
        if (status === 403) {
          return `Access denied for current role (HTTP 403): ${msg}`;
        }
        return msg;
      }
      return err instanceof Error ? err.message : "Unexpected error occurred.";
    },
    [signOut]
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      session,
      client,
      authModalOpen,
      setAuthModalOpen,
      sessionError,
      clearSessionError: () => setSessionError(null),
      supabaseAuthConfigured,
      signInWithSupabasePassword,
      signInWithDemoCredentials,
      signInWithBearerToken,
      signOut,
      handleApiError,
    }),
    [
      session,
      client,
      authModalOpen,
      sessionError,
      supabaseAuthConfigured,
      signInWithSupabasePassword,
      signInWithDemoCredentials,
      signInWithBearerToken,
      signOut,
      handleApiError,
    ]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
