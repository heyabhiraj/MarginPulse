"use client";

import { useId, useState, type FormEvent, type ReactNode } from "react";

import { Icon } from "./Icon";
import { useToast } from "./Toast";
import { createCheckoutLink, toApiError, type ApiError } from "../lib/api";

export type CheckoutDefaults = { name?: string; country?: string; externalRef?: string };

type Field = "name" | "country" | "ref";
type Errors = Partial<Record<Field, string>> & { form?: string };

const COUNTRY = /^[A-Za-z]{2}$/;

function validate(name: string, country: string, ref: string): Errors {
  const errors: Errors = {};
  if (!name.trim()) errors.name = "Enter the customer's name.";
  if (!COUNTRY.test(country.trim())) errors.country = "Use the two-letter country code, e.g. US or GB.";
  if (!ref.trim()) errors.ref = "Enter your reference for this customer.";
  return errors;
}

/** 409 on a duplicate `external_ref` gets plain copy; anything else (e.g. plans not synced, 502) is the backend's. */
function failure(error: ApiError): Errors {
  if (error.status === 409 && /external reference|already exists/i.test(error.message)) {
    return { ref: "That customer reference already exists." };
  }
  return { form: error.message || "Couldn't create the Checkout link. Try again." };
}

type CheckoutLinkFormProps = {
  defaults?: CheckoutDefaults;
  compact?: boolean;
  /** The card plan to subscribe to; left out, the backend uses `standard` (Aurva). */
  planKey?: string;
  /** Replaces the country field's hint (onboarding explains billing countries). */
  countryHint?: ReactNode;
  /** Replaces the reference field's hint (the default speaks of contact centers and call records). */
  refHint?: ReactNode;
  /** Example name and reference (default Aurva's `Harbor Telecare` / `cc_harbor`). */
  placeholders?: { name?: string; ref?: string };
  /** Called with the new Checkout URL, after the toast. */
  onCreated?(url: string, customer: { name: string; externalRef: string }): void;
};

/**
 * New customer via Stripe Checkout (UX spec S6 / S7 step 5): name, ISO-2 country and your reference →
 * `POST /setup/checkout-link` → a toast with the URL and an **Open** link (new tab). The customer appears on
 * Margin Pulse once they pay.
 */
export function CheckoutLinkForm({
  defaults,
  compact = false,
  planKey,
  countryHint,
  refHint,
  placeholders,
  onCreated,
}: CheckoutLinkFormProps) {
  const toast = useToast();
  const ids = useId();
  const [name, setName] = useState(defaults?.name ?? "");
  const [country, setCountry] = useState(defaults?.country ?? "");
  const [ref, setRef] = useState(defaults?.externalRef ?? "");
  const [errors, setErrors] = useState<Errors>({});
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const found = validate(name, country, ref);
    setErrors(found);
    if (Object.keys(found).length) return;
    setBusy(true);
    try {
      const { url } = await createCheckoutLink({
        name: name.trim(),
        country: country.trim().toUpperCase(),
        external_ref: ref.trim(),
        ...(planKey ? { plan_key: planKey } : {}),
      });
      toast.show({
        title: "Checkout link created",
        ttl: 20_000,
        body: (
          <>
            <code className="t-url">{url}</code>
            <span className="t-actions">
              <a className="btn btn-secondary btn-sm" href={url} target="_blank" rel="noopener noreferrer">
                Open
                <Icon name="external" />
                <span className="sr-only">(opens Stripe Checkout in a new tab)</span>
              </a>
            </span>
          </>
        ),
      });
      onCreated?.(url, { name: name.trim(), externalRef: ref.trim() });
    } catch (err) {
      setErrors(failure(toApiError(err)));
    } finally {
      setBusy(false);
    }
  }

  const field = (key: Field, label: string, value: string, set: (v: string) => void, extra: { hint?: ReactNode; placeholder?: string; maxLength?: number; mono?: boolean }) => {
    const id = `${ids}-${key}`;
    const error = errors[key];
    return (
      <div className={`field co-${key}`}>
        <label htmlFor={id}>{label}</label>
        <input
          id={id}
          className={`input${extra.mono ? " mono" : ""}`}
          value={value}
          placeholder={extra.placeholder}
          maxLength={extra.maxLength}
          autoComplete="off"
          spellCheck={false}
          onChange={(e) => {
            set(e.target.value);
            if (errors[key] || errors.form) setErrors((prev) => ({ ...prev, [key]: undefined, form: undefined }));
          }}
          aria-invalid={error ? true : undefined}
          aria-describedby={extra.hint ? `${id}-hint ${id}-err` : `${id}-err`}
        />
        {extra.hint ? (
          <p className="help" id={`${id}-hint`}>
            {extra.hint}
          </p>
        ) : null}
        <p className="field-err" id={`${id}-err`}>
          {error ? (
            <>
              <Icon name="alert" />
              {error}
            </>
          ) : null}
        </p>
      </div>
    );
  };

  return (
    <form className={`co-form${compact ? " compact" : ""}`} onSubmit={submit} noValidate>
      {field("name", "Customer name", name, setName, { placeholder: placeholders?.name ?? "Harbor Telecare", maxLength: 200 })}
      {field("country", "Country", country, setCountry, { hint: countryHint ?? "Two letters, e.g. US or GB.", placeholder: "GB", maxLength: 2 })}
      {field("ref", "Your reference", ref, setRef, {
        hint: refHint ?? (
          <>
            Your ID for this contact center; call records send it as <code>customer</code>.
          </>
        ),
        placeholder: placeholders?.ref ?? "cc_harbor",
        maxLength: 100,
        mono: true,
      })}
      <p className="field-err co-err" role="alert">
        {errors.form ? (
          <>
            <Icon name="alert" />
            {errors.form}
          </>
        ) : null}
      </p>
      <button type="submit" className={`btn btn-primary btn-sm${busy ? " is-loading" : ""}`} aria-disabled={busy || undefined}>
        {busy ? <Icon name="spinner" spin /> : <Icon name="link" />}
        Create Checkout link
      </button>
    </form>
  );
}
