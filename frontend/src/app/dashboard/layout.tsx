"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";

import { AppShell } from "../../components/AppShell";
import { Icon } from "../../components/Icon";
import { Brand, Logomark } from "../../components/Logomark";
import { ApiError, login, logout, me } from "../../lib/api";
import type { Me } from "../../lib/types";

type Session = { status: "checking" } | { status: "signed_out" } | { status: "signed_in"; user: Me };

function signInError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "That email and password don't match.";
    if (error.status === 429) return "Too many sign-in attempts. Wait a minute and try again.";
    if (error.status === 0) return "Can't reach MarginPulse. Check that the backend is running.";
  }
  return "Sign-in didn't work. Try again in a moment.";
}

/** S0 — split layout: brand gradient panel + form (UX spec §5). */
function SignIn({ onSignedIn }: { onSignedIn(user: Me): void }) {
  const financeEmail = process.env.NEXT_PUBLIC_DEMO_EMAIL ?? "finance@aurva.example";
  const salesEmail = process.env.NEXT_PUBLIC_DEMO_SALES_EMAIL ?? "sales@aurva.example";
  const demoPassword = process.env.NEXT_PUBLIC_DEMO_PASSWORD ?? "demo@1234567"; // sandbox demo password, shown on purpose
  const [email, setEmail] = useState(financeEmail);
  const [password, setPassword] = useState(demoPassword);
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const emailRef = useRef<HTMLInputElement>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const result = await login(email.trim(), password);
      // /auth/me is the source of truth for the identity (it may carry the role).
      const user = await me().catch(() => result.user);
      setPassword("");
      onSignedIn(user);
    } catch (err) {
      setError(signInError(err));
      // The button was disabled while signing in, so focus went nowhere useful: start again at the email.
      emailRef.current?.focus();
    } finally {
      setBusy(false);
    }
  }

  const invalid = error ? true : undefined;
  return (
    <div className="login">
      <section className="login-art" aria-label="About MarginPulse">
        <span className="lshape a" aria-hidden="true" />
        <span className="lshape b" aria-hidden="true" />
        <span className="lshape c" aria-hidden="true" />
        <div className="login-brand">
          <Brand size={40} />
        </div>
        <p className="login-tag">Every minute priced above cost. Every invoice verified before it charges.</p>
        <p className="login-foot">
          Margin Guard for voice-AI vendors that bill contact centers per minute through Stripe.
        </p>
      </section>
      <main className="login-main" id="main" tabIndex={-1}>
        <div className="login-card">
          <Link className="login-home" href="/">
            <Icon name="arrowL" /> Back to home
          </Link>
          <h1>Welcome back</h1>
          <p className="sub">Sign in to your workspace</p>
          <div className="demo-logins" role="group" aria-label="Demo accounts">
            <span className="demo-logins-label">Demo accounts (Stripe sandbox)</span>
            <div className="demo-logins-row">
              <button type="button" className="btn btn-secondary" onClick={() => { setEmail(financeEmail); setPassword(demoPassword); }}>
                Finance admin
              </button>
              <button type="button" className="btn btn-secondary" onClick={() => { setEmail(salesEmail); setPassword(demoPassword); }}>
                Sales (deal desk)
              </button>
            </div>
            <small>
              Password for both: <code>{demoPassword}</code>. Pick a role to fill the form, then sign in. Finance approves overrides; sales requests them.
            </small>
          </div>
          <form onSubmit={submit} noValidate>
            <div className="field">
              <label htmlFor="li-email">Work email</label>
              <div className="control has-icon">
                <span className="lead">
                  <Icon name="mail" />
                </span>
                <input
                  ref={emailRef}
                  className="input"
                  id="li-email"
                  type="email"
                  autoComplete="username"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  aria-describedby="li-err"
                  aria-invalid={invalid}
                />
              </div>
            </div>
            <div className="field">
              <label htmlFor="li-pw">Password</label>
              <div className="control has-icon">
                <span className="lead">
                  <Icon name="lock" />
                </span>
                <input
                  className="input input-pw"
                  id="li-pw"
                  type={showPassword ? "text" : "password"}
                  autoComplete="current-password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  aria-describedby="li-err"
                  aria-invalid={invalid}
                />
                <button
                  type="button"
                  className="icon-btn sm pw-toggle"
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  aria-pressed={showPassword}
                  onClick={() => setShowPassword((v) => !v)}
                >
                  <Icon name="eye" />
                </button>
              </div>
            </div>
            <p className="field-err" id="li-err" role="alert">
              {error ? (
                <>
                  <Icon name="alert" />
                  {error}
                </>
              ) : null}
            </p>
            <button type="submit" className={`btn btn-primary btn-block${busy ? " is-loading" : ""}`} disabled={busy}>
              {busy ? <Icon name="spinner" spin /> : null}
              Sign in
              {busy ? null : <Icon name="arrowR" />}
            </button>
          </form>
          <div className="login-demo">
            <p>
              <Link href="/register">New company? Create a workspace</Link>
            </p>
            <p>Local demo accounts (finance admin and deal desk) are listed in the setup guide.</p>
          </div>
        </div>
      </main>
    </div>
  );
}

/** Signed-in gate for every `/dashboard` route: S0 sign-in until `/auth/me` succeeds, then the AppShell. */
export default function DashboardLayout({ children }: { children: ReactNode }) {
  const [session, setSession] = useState<Session>({ status: "checking" });

  useEffect(() => {
    let cancelled = false;
    me()
      .then((user) => !cancelled && setSession({ status: "signed_in", user }))
      .catch(() => !cancelled && setSession({ status: "signed_out" }));
    return () => {
      cancelled = true;
    };
  }, []);

  const signOut = useCallback(async () => {
    try {
      await logout();
    } catch {
      /* the cookie may already be gone; show sign-in either way */
    }
    setSession({ status: "signed_out" });
  }, []);
  const expired = useCallback(() => setSession({ status: "signed_out" }), []);

  if (session.status === "checking") {
    return (
      <main className="login-checking" aria-busy="true">
        <Logomark size={40} />
        <p>Checking your session…</p>
      </main>
    );
  }
  if (session.status === "signed_out") {
    return <SignIn onSignedIn={(user) => setSession({ status: "signed_in", user })} />;
  }
  return (
    <AppShell user={session.user} onSignOut={signOut} onSessionExpired={expired}>
      {children}
    </AppShell>
  );
}
