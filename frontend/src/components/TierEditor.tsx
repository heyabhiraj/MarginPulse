"use client";

import { useEffect, useId, useRef } from "react";

import { Icon } from "./Icon";
import { exampleLine, pricePer, readTierDrafts, type TierDraft, type UnitView } from "../lib/units";

/** The plan builder takes 1–5 tiers (backend `PlanIn.tiers`). */
export const MAX_TIERS = 5;

type TierEditorProps = {
  /** The unit the prices are for: names the price column ("Price per 1K tokens") and the example. */
  view: UnitView;
  /** The rows as typed; read them with `readTierDrafts` (lib/units) on submit. */
  tiers: TierDraft[];
  onChange(next: TierDraft[]): void;
  disabled?: boolean;
  /** Show each field's problem, e.g. after a submit attempt. The live example needs valid rows either way. */
  showErrors?: boolean;
};

function example(tiers: ReturnType<typeof readTierDrafts>["tiers"], view: UnitView): string | null {
  if (!tiers) return null;
  try {
    return exampleLine(tiers, view);
  } catch {
    return null;
  }
}

/**
 * Graduated tier rows (self-serve spec §4 / §10): "Up to" in display units — blank means unlimited, last row only —
 * and the price per display unit in dollars, with the live example charge Stripe would bill ("40,000 tokens → $0.08").
 * Column labels show on the first row; later rows keep them for screen readers inside a "Tier n" group.
 */
export function TierEditor({ view, tiers, onChange, disabled = false, showErrors = false }: TierEditorProps) {
  const ids = useId();
  const addRef = useRef<HTMLButtonElement>(null);
  const rowsRef = useRef<HTMLOListElement>(null);
  const refocus = useRef<number | null>(null);
  const read = readTierDrafts(tiers);
  const line = example(read.tiers, view);
  const priceLabel = `Price per ${pricePer(view)}`;

  const patch = (index: number, change: Partial<TierDraft>) =>
    onChange(tiers.map((tier, i) => (i === index ? { ...tier, ...change } : tier)));
  const add = () => {
    if (tiers.length < MAX_TIERS) onChange([...tiers, { up_to: "", price: "" }]);
  };
  const remove = (index: number) => {
    refocus.current = index;
    onChange(tiers.filter((_, i) => i !== index));
  };
  // The removed row's button is gone: once the new rows are rendered, focus "Add tier", or, while it is still
  // disabled (at the 5-tier cap), the first input of the row that took the removed row's place.
  useEffect(() => {
    const removed = refocus.current;
    if (removed == null) return;
    refocus.current = null;
    if (addRef.current && !addRef.current.disabled) addRef.current.focus();
    else {
      const rows = rowsRef.current?.querySelectorAll<HTMLInputElement>("li.tier-row input");
      const row = Math.min(Math.max(removed - 1, 0), tiers.length - 1);
      rows?.[row * 2]?.focus();
    }
  }, [tiers.length]);

  return (
    <fieldset className="tier-editor" disabled={disabled} aria-describedby={`${ids}-help`}>
      <legend className="field-label">Usage tiers</legend>
      <p className="help" id={`${ids}-help`}>
        Each tier prices the {view.plural} between the tier before it and its own Up to. Leave the last Up to blank: it
        covers everything above.
      </p>
      <ol className="tier-rows" ref={rowsRef}>
        {tiers.map((tier, index) => {
          const last = index === tiers.length - 1;
          const upId = `${ids}-up-${index}`;
          const priceId = `${ids}-price-${index}`;
          const errors = showErrors ? read.errors[index] ?? {} : {};
          const labelClass = index === 0 ? undefined : "sr-only";
          return (
            <li key={index} className="tier-row">
              <fieldset>
                <legend className="sr-only">{`Tier ${index + 1}`}</legend>
                <div className="tier-cell">
                  <label htmlFor={upId} className={labelClass}>
                    Up to
                  </label>
                  <input
                    id={upId}
                    className="input num"
                    inputMode="numeric"
                    autoComplete="off"
                    placeholder={last ? "Unlimited" : "10,000"}
                    value={tier.up_to}
                    onChange={(e) => patch(index, { up_to: e.target.value })}
                    aria-invalid={errors.up_to ? true : undefined}
                    aria-describedby={`${upId}-err`}
                  />
                  <p className="field-err" id={`${upId}-err`}>
                    {errors.up_to ? (
                      <>
                        <Icon name="alert" />
                        {errors.up_to}
                      </>
                    ) : null}
                  </p>
                </div>
                <div className="tier-cell">
                  <label htmlFor={priceId} className={labelClass}>
                    {priceLabel}
                  </label>
                  <div className="control tier-price">
                    <span className="lead" aria-hidden="true">
                      $
                    </span>
                    <input
                      id={priceId}
                      className="input num"
                      inputMode="decimal"
                      autoComplete="off"
                      placeholder="0.002"
                      value={tier.price}
                      onChange={(e) => patch(index, { price: e.target.value })}
                      aria-invalid={errors.price ? true : undefined}
                      aria-describedby={`${priceId}-err`}
                    />
                  </div>
                  <p className="field-err" id={`${priceId}-err`}>
                    {errors.price ? (
                      <>
                        <Icon name="alert" />
                        {errors.price}
                      </>
                    ) : null}
                  </p>
                </div>
                <div className="tier-cell tier-remove">
                  {tiers.length > 1 ? (
                    <button type="button" className="icon-btn sm" aria-label={`Remove tier ${index + 1}`} onClick={() => remove(index)}>
                      <Icon name="trash" />
                    </button>
                  ) : null}
                </div>
              </fieldset>
            </li>
          );
        })}
      </ol>
      <div className="tier-foot">
        <button ref={addRef} type="button" className="btn btn-ghost btn-sm" onClick={add} disabled={tiers.length >= MAX_TIERS}>
          Add tier
        </button>
        {tiers.length >= MAX_TIERS ? <span className="help">{`Up to ${MAX_TIERS} tiers.`}</span> : null}
      </div>
      <p className="tier-example">
        {line ? (
          <>
            <span className="muted">Example: </span>
            <strong className="num">{line}</strong>
          </>
        ) : (
          <span className="muted">Fill in every tier to see what a month would cost.</span>
        )}
      </p>
    </fieldset>
  );
}
