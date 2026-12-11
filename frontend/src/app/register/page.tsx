"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { Icon } from "../../components/Icon";
import { Brand } from "../../components/Logomark";
import { ApiError, register, toApiError } from "../../lib/api";

const MIN_PASSWORD = 10;

function registerError(error: unknown): string {
  const err = toApiError(error);
  if (err.status === 409) return "An account with this email already exists.";
  if (err.status === 429) return "Too many attempts. Wait a minute and try again.";
  if (err.status === 0) return "Can't reach MarginPulse. Check that the backend is running.";
  return err.message || "We couldn't create the workspace. Try again in a moment.";
}

/** `/register` — S0 split layout with the create-workspace form; success lands on onboarding (spec §2). */
export default function RegisterPage() {
  const router = useRouter();
  const [company, setCompany] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const passwordRef = useRef<HTMLInputElement>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setError("");
    if (password.length < MIN_PASSWORD) {
      setError("Use at least 10 characters.");
      passwordRef.current?.focus();
      return;
    }
    setBusy(true);
    try {
      await register({ company_name: company.trim(), email: email.trim(), password });
      setPassword("");
      router.push("/dashboard/onboarding");
    } catch (err) {
      setError(registerError(err instanceof ApiError ? err : toApiError(err)));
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
        <p className="login-tag">Every unit priced above cost. Every invoice verified before it charges.</p>
        <p className="login-foot">Margin Guard for usage-based SaaS that bills through Stripe.</p>
      </section>
      <main className="login-main" id="main" tabIndex={-1}>
        <div className="login-card">
          <h1>Create your workspace</h1>
          <p className="sub">Set up your company and its first admin account</p>
          <form onSubmit={submit} noValidate>
            <div className="field">
              <label htmlFor="rg-company">Company name</label>
              <input
                className="input"
                id="rg-company"
                type="text"
                autoComplete="organization"
                required
                maxLength={100}
                value={company}
                onChange={(e) => setCompany(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="rg-email">Work email</label>
              <div className="control has-icon">
                <span className="lead">
                  <Icon name="mail" />
                </span>
                <input
                  className="input"
                  id="rg-email"
                  type="email"
                  autoComplete="username"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </div>
            </div>
            <div className="field">
              <label htmlFor="rg-pw">Password</label>
              <div className="control has-icon">
                <span className="lead">
                  <Icon name="lock" />
                </span>
                <input
                  ref={passwordRef}
                  className="input input-pw"
                  id="rg-pw"
                  type={showPassword ? "text" : "password"}
                  autoComplete="new-password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  aria-describedby="rg-hint"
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
              <p className="gate" id="rg-hint">
                At least 10 characters
              </p>
            </div>
            {error ? (
              <p className="field-err" role="alert">
                <Icon name="alert" />
                {error}
              </p>
            ) : null}
            <button type="submit" className={`btn btn-primary btn-block${busy ? " is-loading" : ""}`} disabled={busy}>
              {busy ? <Icon name="spinner" spin /> : null}
              CREATE WORKSPACE
              {busy ? null : <Icon name="arrowR" />}
            </button>
          </form>
          <div className="login-demo">
            <p>
              <Link href="/dashboard">Already have an account? Sign in</Link>
            </p>
          </div>
        </div>
      </main>
    </div>
  );
}
