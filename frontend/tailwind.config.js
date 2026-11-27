/** @type {import('tailwindcss').Config} */
const c = (v) => `hsl(var(--${v}) / <alpha-value>)`;
export default {
  darkMode: ["class"],
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: { sans: ['"Inter Variable"', "Inter", "system-ui", "sans-serif"], mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"] },
      fontSize: { "2xs": ["0.6875rem", "1rem"], xs: ["0.75rem", "1.125rem"], sm: ["0.8125rem", "1.25rem"], base: ["0.875rem", "1.375rem"] },
      colors: {
        bg: c("bg"), surface: c("surface"), raised: c("raised"), muted: c("muted"), border: c("border"), "border-strong": c("border-strong"),
        fg: c("fg"), "fg-muted": c("fg-muted"), "fg-subtle": c("fg-subtle"),
        accent: { DEFAULT: c("accent"), fg: c("accent-fg"), soft: c("accent-soft") },
        sidebar: { DEFAULT: c("sidebar"), fg: c("sidebar-fg"), muted: c("sidebar-muted"), active: c("sidebar-active"), border: c("sidebar-border") },
        ok: { DEFAULT: c("ok"), soft: c("ok-soft") }, warn: { DEFAULT: c("warn"), soft: c("warn-soft") },
        crit: { DEFAULT: c("crit"), soft: c("crit-soft") }, unknown: { DEFAULT: c("unknown"), soft: c("unknown-soft") },
        stale: { DEFAULT: c("stale"), soft: c("stale-soft") }, info: { DEFAULT: c("info"), soft: c("info-soft") },
      },
      borderRadius: { DEFAULT: "5px", md: "6px", lg: "8px" },
      boxShadow: { pop: "0 4px 16px -4px hsl(var(--shadow) / 0.18), 0 1px 2px hsl(var(--shadow) / 0.08)" },
      keyframes: { "fade-in": { from: { opacity: "0" }, to: { opacity: "1" } }, "slide-in": { from: { transform: "translateX(16px)", opacity: "0" }, to: { transform: "none", opacity: "1" } } },
      animation: { "fade-in": "fade-in 120ms ease-out", "slide-in": "slide-in 160ms ease-out" },
    },
  },
  plugins: [],
};
