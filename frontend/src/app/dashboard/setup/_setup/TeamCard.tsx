"use client";

import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";

import { Icon } from "../../../../components/Icon";
import { addTeamMember, listTeam, toApiError } from "../../../../lib/api";
import type { NewTeamMember, Role, TeamMember } from "../../../../lib/types";

const ROLE_LABEL: Record<Role, string> = { finance_admin: "Finance admin", deal_desk: "Deal desk" };

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/** Team: members with a role chip; finance admins add teammates and see the temporary password once (spec §2). */
export function TeamCard({ finance }: { finance: boolean }) {
  const ids = useId();
  const [members, setMembers] = useState<TeamMember[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [adding, setAdding] = useState(false);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("deal_desk");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // The temporary password lives in component state only: never persisted, never logged.
  const [created, setCreated] = useState<NewTeamMember | null>(null);
  const [copied, setCopied] = useState<"" | "yes" | "no">("");

  const copyRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (created) copyRef.current?.focus(); // the Add form just unmounted: land on the password's Copy button
  }, [created]);

  const load = useCallback(() => {
    listTeam()
      .then((r) => {
        setMembers(r.members);
        setLoadError("");
      })
      .catch((err) => setLoadError(toApiError(err).message));
  }, []);
  useEffect(load, [load]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!email.trim()) {
      setError("Enter the teammate's work email.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const result = await addTeamMember(email.trim(), role);
      setCreated(result);
      setCopied("");
      setEmail("");
      setAdding(false);
      load();
    } catch (err) {
      const e = toApiError(err);
      setError(e.status === 409 ? "That email already has an account." : e.message);
    } finally {
      setBusy(false);
    }
  }

  async function copy() {
    if (!created) return;
    setCopied((await copyText(created.temporary_password)) ? "yes" : "no");
  }

  return (
    <section className="card team-card" aria-labelledby={`${ids}-team`}>
      <h2 id={`${ids}-team`}>Team</h2>
      {members ? (
        <ul className="team-list">
          {members.map((m) => (
            <li key={m.email}>
              <span className="team-email">{m.email}</span>
              <span className="chip">{ROLE_LABEL[m.role] ?? m.role}</span>
            </li>
          ))}
        </ul>
      ) : loadError ? (
        <p className="field-err">{loadError}</p>
      ) : (
        <p>Loading team…</p>
      )}

      {created ? (
        <div className="team-secret" role="status">
          <p>
            <strong>{created.email}</strong> can sign in with this temporary password.
          </p>
          <p className="team-pw">
            <code>{created.temporary_password}</code>
            <button ref={copyRef} type="button" className="btn btn-secondary btn-sm" onClick={copy}>
              <Icon name="copy" />
              Copy
            </button>
          </p>
          <p className="step-note">Share this temporary password now. It won&apos;t be shown again.</p>
          {copied === "yes" ? <p className="step-note">Copied.</p> : null}
          {copied === "no" ? <p className="step-note">Couldn&apos;t copy. Select the password and press Ctrl or ⌘ C.</p> : null}
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setCreated(null)}>
            Done
          </button>
        </div>
      ) : null}

      {!finance ? (
        <p className="gate step-note">
          <Icon name="lock" />
          Only finance admins can add teammates.
        </p>
      ) : null}
      {finance && !adding ? (
        <button type="button" className="btn btn-secondary btn-sm" onClick={() => setAdding(true)}>
          <Icon name="user" />
          Add teammate
        </button>
      ) : null}
      {finance && adding ? (
        <form className="co-form compact" onSubmit={submit} noValidate>
          <div className="field">
            <label htmlFor={`${ids}-em`}>Teammate email</label>
            <input
              className="input"
              id={`${ids}-em`}
              type="email"
              autoComplete="off"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? `${ids}-err` : undefined}
            />
          </div>
          <div className="field">
            <label htmlFor={`${ids}-role`}>Role</label>
            <select className="select" id={`${ids}-role`} value={role} onChange={(e) => setRole(e.target.value as Role)}>
              <option value="finance_admin">Finance admin</option>
              <option value="deal_desk">Deal desk</option>
            </select>
          </div>
          {error ? (
            <p className="field-err" role="alert" id={`${ids}-err`}>
              <Icon name="alert" />
              {error}
            </p>
          ) : null}
          <button type="submit" className={`btn btn-primary btn-sm${busy ? " is-loading" : ""}`} disabled={busy}>
            Add
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => (setAdding(false), setError(""))}>
            Cancel
          </button>
        </form>
      ) : null}
    </section>
  );
}
