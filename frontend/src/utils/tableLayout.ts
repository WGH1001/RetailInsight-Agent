import type { DerivedColumnSpec, PageReportLayout } from "../types";
import { fmtNum } from "./format";

export interface BuiltinColDef {
  key: string;
  label: string;
  group?: string;
}

export interface ResolvedTableCol {
  key: string;
  label: string;
  group?: string;
  isDerived: boolean;
  derived?: DerivedColumnSpec;
}

export function resolveVisibleColumns(
  builtins: BuiltinColDef[],
  layout?: PageReportLayout | null,
  derivedCols?: DerivedColumnSpec[] | null
): ResolvedTableCol[] {
  const hiddenSet = new Set((layout?.hidden_columns || []).filter((k) => k !== "store_name"));
  const colMap = new Map<string, ResolvedTableCol>();

  for (const b of builtins) {
    colMap.set(b.key, {
      key: b.key,
      label: b.label,
      group: b.group,
      isDerived: false
    });
  }

  const derivedKeys: string[] = [];
  for (const dc of derivedCols || []) {
    if (colMap.has(dc.key)) continue;
    colMap.set(dc.key, {
      key: dc.key,
      label: dc.unit ? `${dc.label} (${dc.unit})` : dc.label,
      group: "自定义派生指标",
      isDerived: true,
      derived: dc
    });
    derivedKeys.push(dc.key);
  }

  const orderedKeys: string[] = ["store_name"];
  const seen = new Set<string>(["store_name"]);
  for (const k of layout?.column_order || []) {
    if (colMap.has(k) && !seen.has(k)) {
      orderedKeys.push(k);
      seen.add(k);
    }
  }
  for (const b of builtins) {
    if (!seen.has(b.key)) {
      orderedKeys.push(b.key);
      seen.add(b.key);
    }
  }
  for (const dk of derivedKeys) {
    if (!seen.has(dk)) {
      orderedKeys.push(dk);
      seen.add(dk);
    }
  }

  const out: ResolvedTableCol[] = [];
  for (const k of orderedKeys) {
    if (hiddenSet.has(k)) continue;
    const item = colMap.get(k);
    if (item) out.push(item);
  }
  return out;
}

export function formatDerivedCell(row: object, dc?: DerivedColumnSpec): string {
  if (!dc) return "—";
  const raw = (row as Record<string, unknown>)[dc.key];
  if (raw === null || raw === undefined || raw === "") return "—";
  const num = Number(raw);
  if (!Number.isFinite(num)) return "—";
  const digits = Math.max(0, Math.min(4, dc.digits ?? 2));
  const formatted = fmtNum(num, digits);
  if (dc.unit === "%") return `${formatted}%`;
  return formatted;
}

export function layoutCustomBadge(
  layout?: PageReportLayout | null,
  derivedCols?: DerivedColumnSpec[] | null
): string {
  const hiddenCnt = (layout?.hidden_columns || []).filter((k) => k !== "store_name").length;
  const derivedCnt = (derivedCols || []).length;
  const hasOrder = (layout?.column_order || []).length > 0;
  const parts: string[] = [];
  if (hiddenCnt > 0) parts.push(`隐藏${hiddenCnt}`);
  if (derivedCnt > 0) parts.push(`派生${derivedCnt}`);
  if (hasOrder && parts.length === 0) parts.push("已排序");
  return parts.join(" · ");
}
