export type ThemeId = "teal" | "azure" | "sand" | "lilac" | "rose" | "obsidian";

export interface ThemePreset {
  id: ThemeId;
  name: string;
  tag: string;
  isDark: boolean;
  bgPreview: string;
  primary: string;
  deep: string;
  series: string[];
  axisText: string;
  gridLine: string;
  priorLine: string;
  trackBg: string;
  tooltipBg: string;
  tooltipText: string;
  areaTop: string;
  areaBottom: string;
}

export const THEME_STORAGE_KEY = "retailinsight_theme_v1";

export const THEME_PRESETS: ThemePreset[] = [
  {
    id: "teal",
    name: "清雅青绿",
    tag: "默认浅色",
    isDark: false,
    bgPreview: "#f3f7f6",
    primary: "#008678",
    deep: "#006961",
    series: ["#008678", "#366ec2", "#e08a3c", "#7462d4", "#4ca89c"],
    axisText: "#587085",
    gridLine: "#dde7e6",
    priorLine: "#8ea4be",
    trackBg: "#e5efee",
    tooltipBg: "#132a3e",
    tooltipText: "#ffffff",
    areaTop: "rgba(0, 134, 120, 0.24)",
    areaBottom: "rgba(0, 134, 120, 0.01)"
  },
  {
    id: "azure",
    name: "晴空蔚蓝",
    tag: "浅蓝系",
    isDark: false,
    bgPreview: "#f4f7fc",
    primary: "#2563eb",
    deep: "#1d4ed8",
    series: ["#2563eb", "#0f8b76", "#e08a3c", "#6366f1", "#60a5fa"],
    axisText: "#5a6e8c",
    gridLine: "#dce5f4",
    priorLine: "#94a9c9",
    trackBg: "#e4ecf8",
    tooltipBg: "#142642",
    tooltipText: "#ffffff",
    areaTop: "rgba(37, 99, 235, 0.22)",
    areaBottom: "rgba(37, 99, 235, 0.01)"
  },
  {
    id: "sand",
    name: "暖砂米金",
    tag: "浅暖金系",
    isDark: false,
    bgPreview: "#faf7f2",
    primary: "#a6742e",
    deep: "#8b5d1e",
    series: ["#a6742e", "#2e7d6b", "#4a6fa8", "#c86743", "#caa15e"],
    axisText: "#756553",
    gridLine: "#e8dfd1",
    priorLine: "#b2a08c",
    trackBg: "#efe7da",
    tooltipBg: "#2d2216",
    tooltipText: "#ffffff",
    areaTop: "rgba(166, 116, 46, 0.24)",
    areaBottom: "rgba(166, 116, 46, 0.01)"
  },
  {
    id: "lilac",
    name: "晨雾薰紫",
    tag: "浅薰紫系",
    isDark: false,
    bgPreview: "#f6f5fb",
    primary: "#6b54c2",
    deep: "#553ea8",
    series: ["#6b54c2", "#198574", "#d97757", "#3f72c9", "#9d8be0"],
    axisText: "#68617f",
    gridLine: "#e3dff2",
    priorLine: "#a39bbf",
    trackBg: "#e9e5f6",
    tooltipBg: "#221c38",
    tooltipText: "#ffffff",
    areaTop: "rgba(107, 84, 194, 0.22)",
    areaBottom: "rgba(107, 84, 194, 0.01)"
  },
  {
    id: "rose",
    name: "樱岚珊瑚",
    tag: "浅暖玫系",
    isDark: false,
    bgPreview: "#fcf6f7",
    primary: "#be5268",
    deep: "#a23e53",
    series: ["#be5268", "#1e8474", "#d68a38", "#6a67ce", "#df8a9c"],
    axisText: "#7a5f68",
    gridLine: "#efe0e4",
    priorLine: "#b79ca5",
    trackBg: "#f3e5e9",
    tooltipBg: "#311b22",
    tooltipText: "#ffffff",
    areaTop: "rgba(190, 82, 104, 0.22)",
    areaBottom: "rgba(190, 82, 104, 0.01)"
  },
  {
    id: "obsidian",
    name: "曜石夜幕",
    tag: "护眼暗色",
    isDark: true,
    bgPreview: "#101a2b",
    primary: "#5de0c8",
    deep: "#135d66",
    series: ["#5de0c8", "#7ab0ff", "#f0a45d", "#a796ff", "#4cc2b8"],
    axisText: "#9ab0c8",
    gridLine: "#283a54",
    priorLine: "#6f86a4",
    trackBg: "#253750",
    tooltipBg: "#0d1626",
    tooltipText: "#e5eef9",
    areaTop: "rgba(93, 224, 200, 0.26)",
    areaBottom: "rgba(93, 224, 200, 0.02)"
  }
];

export function isValidThemeId(raw: string | null | undefined): raw is ThemeId {
  return THEME_PRESETS.some((t) => t.id === raw);
}

export function getThemePreset(id: ThemeId): ThemePreset {
  return THEME_PRESETS.find((t) => t.id === id) ?? THEME_PRESETS[0];
}

export function loadSavedTheme(): ThemeId {
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY);
    if (isValidThemeId(raw)) return raw;
  } catch {
    // ignore storage errors
  }
  return "teal";
}

export function applyThemeToDom(id: ThemeId): void {
  document.body.dataset.theme = id;
  try {
    localStorage.setItem(THEME_STORAGE_KEY, id);
  } catch {
    // ignore storage errors
  }
}
