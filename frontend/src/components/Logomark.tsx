import { useId } from "react";

/**
 * UX spec §6.3: rounded-square badge in the brand gradient with a white pulse line that stays above a lime floor
 * line — "the pulse never drops below the floor". Decorative; pair it with the "MarginPulse" wordmark.
 */
export function Logomark({ size = 32 }: { size?: number }) {
  const gradientId = `mpg-${useId().replace(/:/g, "")}`;
  return (
    <svg className="logomark" width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#124b43" />
          <stop offset=".55" stopColor="#287367" />
          <stop offset="1" stopColor="#529486" />
        </linearGradient>
      </defs>
      <rect width="32" height="32" rx="9" fill={`url(#${gradientId})`} />
      <path d="M7 23.5h18" stroke="#daf6af" strokeWidth="2" strokeLinecap="round" />
      <path
        d="M6 16h5l2.5-7.5 3 11 2-3.5H26"
        fill="none"
        stroke="#fff"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/** Logomark + Manrope wordmark. */
export function Brand({ size = 32 }: { size?: number }) {
  return (
    <>
      <Logomark size={size} />
      <span className="wordmark">MarginPulse</span>
    </>
  );
}
