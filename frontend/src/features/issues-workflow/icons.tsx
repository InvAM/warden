import type { SVGProps } from "react";

// Icons the shared set (components/Icon.tsx) does not have. Same 24px grid and stroke.
const PATHS = {
  star: <path d="m12 3.8 2.5 5.1 5.6.8-4 3.9 1 5.6-5.1-2.6-5 2.6 1-5.6-4.1-3.9 5.6-.8Z" />,
  bellOff: (
    <>
      <path d="M8.5 5.2A6 6 0 0 1 18 11v4M6 11v5.5l-1.5 2h12" />
      <path d="M10 20.5a2 2 0 0 0 4 0M4 4l16 16" />
    </>
  ),
  merge: <path d="M6 4v4a6 6 0 0 0 6 6h0a6 6 0 0 1 6 6M18 4v4a6 6 0 0 1-3 5.2M12 14v6" />,
  split: <path d="M12 20v-6M12 14 6 8V4M12 14l6-6V4M4 6.5 6 4l2 2.5M16 6.5 18 4l2 2.5" />,
  pin: <path d="M9 4.5h6M10 4.5v5L7 13h10l-3-3.5v-5M12 13v6.5" />,
  userPlus: (
    <>
      <circle cx="10" cy="8" r="3.5" />
      <path d="M3.5 19.5a6.5 6.5 0 0 1 11.5-4.1M18.5 14v6M15.5 17h6" />
    </>
  ),
  help: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M9.6 9.5a2.5 2.5 0 1 1 3.6 2.2c-.8.4-1.2 1-1.2 1.8v.5M12 16.8v.01" />
    </>
  ),
  history: (
    <>
      <path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3L4.5 9" />
      <path d="M4.5 4.5V9H9M12 8v4.5l3 1.5" />
    </>
  ),
  bookmark: <path d="M7 4.5h10v15l-5-3.5-5 3.5Z" />,
} as const;

export type WfIconName = keyof typeof PATHS;

export function WfIcon({
  name,
  size = 16,
  filled = false,
  ...rest
}: Omit<SVGProps<SVGSVGElement>, "name"> & { name: WfIconName; size?: number; filled?: boolean }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={filled ? "currentColor" : "none"}
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {PATHS[name]}
    </svg>
  );
}
