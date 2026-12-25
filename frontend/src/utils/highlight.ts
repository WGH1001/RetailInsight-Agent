import type { ViewHighlightRule } from "../types";

export function matchesHighlightRule(
  row: object,
  rule: ViewHighlightRule | null | undefined
): boolean {
  if (!rule || !rule.field) return false;
  const raw = (row as Record<string, unknown>)[rule.field];
  if (raw === null || raw === undefined || raw === "") return false;
  const num = Number(raw);
  if (!Number.isFinite(num)) return false;
  const target = Number(rule.value);
  if (rule.op === "lt") return num < target;
  if (rule.op === "lte") return num <= target;
  if (rule.op === "gt") return num > target;
  if (rule.op === "gte") return num >= target;
  if (rule.op === "eq") return Math.abs(num - target) < 1e-6;
  return false;
}

export function rowHighlightClass(
  row: object,
  rule: ViewHighlightRule | null | undefined
): string {
  if (!matchesHighlightRule(row, rule)) return "";
  if (rule?.tone === "good") return "row-hl-good";
  if (rule?.tone === "accent") return "row-hl-accent";
  return "row-hl-warn";
}

export function applyTopN<T>(rows: T[], topN: number | null | undefined): T[] {
  if (!topN || topN <= 0 || rows.length <= topN) return rows;
  return rows.slice(0, topN);
}

export function countHighlightedRows<T extends object>(
  rows: T[],
  rule: ViewHighlightRule | null | undefined
): number {
  if (!rule) return 0;
  let cnt = 0;
  for (const r of rows) {
    if (matchesHighlightRule(r, rule)) cnt += 1;
  }
  return cnt;
}
