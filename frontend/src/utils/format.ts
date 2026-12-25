export function fmtNum(val: number | null | undefined, digits = 0): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  return val.toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits
  });
}

export function fmtWan(val: number | null | undefined, digits = 2): string {
  return fmtNum(val, digits);
}

export function fmtPct(val: number | null | undefined, digits = 2): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  return `${fmtNum(val, digits)}%`;
}

export function fmtSignedPct(val: number | null | undefined, digits = 2): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const sign = val >= 0 ? "+" : "−";
  return `${sign}${fmtNum(Math.abs(val), digits)}%`;
}

export function fmtSignedWan(val: number | null | undefined, digits = 2): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  const sign = val >= 0 ? "+" : "−";
  return `${sign}${fmtNum(Math.abs(val), digits)}`;
}

export function yoyClass(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "";
  return val >= 0 ? "up" : "down";
}

export function rateBarColor(ratePct: number | null | undefined, goodPct = 100, warnPct = 90): string {
  if (ratePct === null || ratePct === undefined) return "var(--muted)";
  if (ratePct >= goodPct) return "var(--good)";
  if (ratePct >= warnPct) return "var(--blue)";
  return "var(--warn)";
}

export function clampPct(val: number | null | undefined): number {
  if (val === null || val === undefined || !Number.isFinite(val)) return 0;
  return Math.max(0, Math.min(100, val));
}

export function fmtSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes >= 1048576) return `${(bytes / 1048576).toFixed(2)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${bytes} B`;
}
