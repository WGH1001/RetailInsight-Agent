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

interface BeijingTimeParts {
  yyyy: string;
  mm: string;
  dd: string;
  hh: string;
  mi: string;
  ss: string;
}

function toBeijingParts(iso: string | null | undefined): BeijingTimeParts | null {
  if (!iso || !iso.trim()) return null;
  let normalized = iso.trim().replace(" ", "T");
  // 兼容历史 SQLite 丢失时区后缀的 UTC 字符串：无 Z 或 ±HH:MM 时自动补 Z 再转东八区
  if (!/(Z|[+-]\d{2}:?\d{2})$/i.test(normalized)) {
    normalized += "Z";
  }
  const parsed = new Date(normalized);
  if (Number.isNaN(parsed.getTime())) return null;
  const bj = new Date(parsed.getTime() + 8 * 3600 * 1000);
  return {
    yyyy: String(bj.getUTCFullYear()),
    mm: String(bj.getUTCMonth() + 1).padStart(2, "0"),
    dd: String(bj.getUTCDate()).padStart(2, "0"),
    hh: String(bj.getUTCHours()).padStart(2, "0"),
    mi: String(bj.getUTCMinutes()).padStart(2, "0"),
    ss: String(bj.getUTCSeconds()).padStart(2, "0")
  };
}

export function fmtDateTimeCn(iso: string | null | undefined): string {
  const p = toBeijingParts(iso);
  if (!p) return iso ? String(iso).slice(0, 19).replace("T", " ") : "—";
  return `${p.yyyy}-${p.mm}-${p.dd} ${p.hh}:${p.mi}:${p.ss}`;
}

export function fmtShortTimeCn(iso: string | null | undefined): string {
  const p = toBeijingParts(iso);
  if (!p) return iso ? String(iso).slice(5, 16).replace("T", " ") : "";
  return `${p.mm}-${p.dd} ${p.hh}:${p.mi}`;
}
