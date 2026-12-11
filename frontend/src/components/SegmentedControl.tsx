"use client";

import { useRef, type KeyboardEvent, type ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

export type SegmentOption<T extends string> = {
  value: T;
  label: ReactNode;
  icon?: IconName;
  disabled?: boolean;
  /** Shown as a tooltip on a disabled option ("Only finance admins can change the mode."). */
  disabledReason?: string;
};

type SegmentedControlProps<T extends string> = {
  /** Accessible name of the group, e.g. "Request type" or "Mode". */
  label: string;
  value: T;
  options: SegmentOption<T>[];
  onChange(value: T): void;
  /** Stretch options to the full width. */
  block?: boolean;
  className?: string;
  /** ids of elements that describe the group (e.g. a role-gate note). */
  describedBy?: string;
  /** Marks the group as failing validation (aria-invalid). */
  invalid?: boolean;
};

/**
 * Radio group styled as a segmented control (UX spec §6.2): one tab stop (roving tabindex), arrow keys and
 * Home/End move and select, disabled options are skipped and keep their reason as a tooltip.
 */
export function SegmentedControl<T extends string>({
  label,
  value,
  options,
  onChange,
  block = false,
  className,
  describedBy,
  invalid = false,
}: SegmentedControlProps<T>) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const enabled = options.map((o, i) => (o.disabled ? -1 : i)).filter((i) => i >= 0);

  const select = (index: number) => {
    const option = options[index];
    if (!option || option.disabled) return;
    refs.current[index]?.focus();
    if (option.value !== value) onChange(option.value);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const pos = enabled.indexOf(index);
    if (!enabled.length) return;
    let next: number | undefined;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = enabled[(pos + 1) % enabled.length];
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = enabled[(pos - 1 + enabled.length) % enabled.length];
    else if (e.key === "Home") next = enabled[0];
    else if (e.key === "End") next = enabled[enabled.length - 1];
    if (next === undefined) return;
    e.preventDefault();
    select(next);
  };

  const selectedIndex = options.findIndex((o) => o.value === value);
  const tabStop = selectedIndex >= 0 && !options[selectedIndex].disabled ? selectedIndex : enabled[0];
  const cls = ["seg", block ? "block" : "", className ?? ""].filter(Boolean).join(" ");

  return (
    <div className={cls} role="radiogroup" aria-label={label} aria-describedby={describedBy} aria-invalid={invalid || undefined}>
      {options.map((option, index) => (
        <button
          key={option.value}
          ref={(el) => {
            refs.current[index] = el;
          }}
          type="button"
          role="radio"
          aria-checked={option.value === value}
          aria-disabled={option.disabled || undefined}
          tabIndex={index === tabStop ? 0 : -1}
          data-tip={option.disabled ? option.disabledReason : undefined}
          className={option.disabled && option.disabledReason ? "tip-below" : undefined}
          onClick={() => select(index)}
          onKeyDown={(e) => onKeyDown(e, index)}
        >
          {option.icon ? <Icon name={option.icon} /> : null}
          {option.label}
        </button>
      ))}
    </div>
  );
}
