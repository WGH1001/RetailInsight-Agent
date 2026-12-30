export type PageKey =
  | "overview"
  | "online_sales"
  | "member_structure"
  | "member_assets"
  | "multi_month"
  | "ai_brief"
  | "data_center"
  | "rules";
export type DashboardPageKey = "overview" | "online_sales" | "member_structure" | "member_assets";
export type UserRole = "ADMIN" | "ANALYST" | "VIEWER";

export interface UserProfile {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  scope_supervisors: string[];
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_at_iso: string;
  user: UserProfile;
}

export interface ReportCatalogItem {
  report_key: string;
  name: string;
  system: string;
  period: string;
  area_policy: string;
  file_ext: string;
  contains_pii: boolean;
  optional?: boolean;
  description: string;
}

export interface UpstreamConnection {
  id: number;
  name: string;
  base_url: string;
  tenant_id: string;
  username: string;
  auth_mode: "api_key" | "password";
  has_api_key: boolean;
  api_key_masked: string;
  has_password: boolean;
  password_masked: string;
  default_area_code: string;
  is_default: boolean;
  is_enabled: boolean;
  updated_at: string;
}

export interface UpstreamConnectionUpsertPayload {
  name: string;
  base_url: string;
  tenant_id: string;
  username?: string;
  password?: string | null;
  api_key?: string | null;
  clear_api_key?: boolean;
  clear_password?: boolean;
  default_area_code: string;
  is_default?: boolean;
  is_enabled?: boolean;
}

export type UpstreamMonthSyncState = "new" | "upgradable" | "synced";

export interface UpstreamAvailableMonthItem {
  target_month: string;
  area_code: string;
  job_id: string;
  upstream_report_count: number;
  created_at: string;
  sync_state: UpstreamMonthSyncState;
  local_version_id: string | null;
  local_job_id: string | null;
  local_parsed_ok_count: number;
  local_file_count: number;
  local_has_4409: boolean;
  local_is_active: boolean;
}

export interface UpstreamAvailableMonthsResponse {
  connection_name: string;
  base_url: string;
  default_area_code: string;
  total_upstream_jobs: number;
  months: UpstreamAvailableMonthItem[];
}

export interface SnapshotFileItem {
  report_key: string;
  filename: string;
  sha256: string;
  size_bytes: number;
  row_count: number;
  parse_status: string;
  warnings: string[];
}

export interface SnapshotVersion {
  version_id: string;
  title: string;
  source_type: string;
  upstream_job_id: string | null;
  target_month: string;
  period_start: string;
  period_end: string;
  area_code: string;
  status: string;
  is_active: boolean;
  created_by: string;
  created_at: string;
  file_count: number;
  parsed_ok_count: number;
  parsed_failed_count: number;
  reconciliation: Record<string, unknown> & {
    all_passed?: boolean;
    core_sales_exact_match?: boolean;
    scope_masked?: boolean;
    auto_activate_blocked_reason?: string | null;
    bi_4406_sales_reference_match?: boolean | null;
    bi_4406_sales_diff_wan?: string | null;
    bi_4406_summary_match?: boolean;
    bi_4407_summary_match?: boolean;
    bi_4104_summary_match?: boolean;
    four_way_sales_wan?: {
      exact_match?: boolean;
      core_exact_match?: boolean;
      all_five_exact_match?: boolean;
      sources?: Record<string, string | null>;
      core_sources?: Record<string, string | null>;
    };
  };
  files: SnapshotFileItem[];
}

export interface SnapshotCleanupCandidate {
  version_id: string;
  title: string;
  target_month: string;
  source_type: string;
  parsed_ok_count: number;
  file_count: number;
  size_bytes: number;
  created_at: string;
  reason: string;
}

export interface SnapshotCleanupResponse {
  dry_run: boolean;
  current_month: string;
  policy: {
    auto_cleanup_enabled: boolean;
    keep_current_month: number;
    keep_history_month: number;
    incomplete_ttl_days: number;
  };
  total_snapshots: number;
  delete_count: number;
  deleted_count: number;
  keep_count: number;
  reclaimable_bytes: number;
  reclaimed_bytes: number;
  protected_summary: {
    active_count: number;
    manual_upload_count: number;
    month_anchor_count: number;
    recent_incomplete_count: number;
  };
  candidates: SnapshotCleanupCandidate[];
  deleted_version_ids: string[];
}

export interface FilterState {
  version_id: string;
  line: string;
  supervisor: string;
  brand: string;
  biz_type: string;
  hide_closed_zero: boolean;
  keyword: string;
  sort_by: string;
  sort_asc: boolean;
}

export interface FilterOptionsResponse {
  version: {
    version_id: string;
    title: string;
    region: string;
    target_month: string;
    period_start: string;
    period_end: string;
    area_code: string;
    upstream_job_id: string | null;
    rule_id: number;
    rule_name: string;
    rule_hash: string;
    reconciliation_passed: boolean;
    four_way_sales_wan: string | null;
  };
  rule: {
    id: number;
    name: string;
    rule_hash: string;
    caliber: RuleCaliberSwitches;
    thresholds: RuleAlertThresholds;
    brand_labels: Record<string, string>;
  };
  options: {
    lines: string[];
    supervisors: string[];
    brands: { code: string; label: string }[];
    biz_types: string[];
    ec_all_task_names: string[];
  };
  total_store_count: number;
  active_store_count: number;
}

export interface DashboardMeta {
  version_id: string;
  title: string;
  region: string;
  target_month: string;
  period_start: string;
  period_end: string;
  area_code: string;
  upstream_job_id: string | null;
  rule_id: number;
  rule_name: string;
  rule_hash: string;
  reconciliation_passed: boolean;
  matched_store_count: number;
  table_row_count: number;
  is_full_region: boolean;
}

export interface RankingItem {
  rank: number;
  key: string;
  label: string;
  sales_wan: number;
  target_wan: number;
  prior_wan: number;
  completion_rate_pct: number | null;
  pace_gap_pp?: number | null;
  sales_share_pct: number | null;
  yoy_pct: number | null;
  store_count: number;
}

export interface DailyTrendPoint {
  day_label: string;
  sale_date: string | null;
  prior_date: string | null;
  sales_wan: number;
  prior_sales_wan: number;
  mall_sales_wan: number;
  yoy_pct: number | null;
}

export interface WeeklyWowRecent {
  recent_range: string;
  prev_range: string;
  recent_days: number;
  prev_days: number;
  recent_sales_wan: number;
  prev_sales_wan: number;
  delta_wan: number | null;
  wow_pct: number | null;
  recent_avg_daily_wan: number | null;
  prev_avg_daily_wan: number | null;
  avg_daily_wow_pct: number | null;
  recent_mall_wan: number;
  prev_mall_wan: number;
  mall_wow_pct: number | null;
}

export interface WeeklyWowWeekItem {
  week_index: number;
  week_label: string;
  start_date: string;
  end_date: string;
  date_range: string;
  days_cnt: number;
  is_partial: boolean;
  sales_wan: number;
  avg_daily_wan: number;
  mall_sales_wan: number;
  mall_share_pct: number | null;
  wow_pct: number | null;
  avg_daily_wow_pct: number | null;
  mall_wow_pct: number | null;
}

export interface WeeklyWowSummary {
  has_data: boolean;
  recent_7d: WeeklyWowRecent | null;
  weeks: WeeklyWowWeekItem[];
}

export interface OverviewStoreRow {
  store_name: string;
  supervisor: string;
  brand: string;
  line: string;
  biz_type: string;
  is_closed: boolean;
  target_wan: number;
  sales_wan: number;
  completion_rate_pct: number | null;
  pace_gap_pp?: number | null;
  prior_wan: number;
  yoy_pct: number | null;
  atv_yuan: number | null;
  atv_yoy_pct: number | null;
  upt: number | null;
  upt_yoy_pct: number | null;
  big_order_cnt: number;
  big_order_yoy_pct: number | null;
  four_plus_rate_pct: number | null;
  four_plus_yoy_pct: number | null;
}

export interface OverviewResponse {
  meta: DashboardMeta;
  kpis: {
    sales: {
      achieved_wan: number;
      achieved_wan_exact: string;
      achieved_yuan: string;
      yoy_pct: number | null;
      four_way_reconciled: boolean;
    };
    completion: {
      rate_pct: number | null;
      target_wan: number;
      target_yuan: string;
      time_pace_pct?: number | null;
      pace_gap_pp?: number | null;
      elapsed_days?: number | null;
      total_month_days?: number | null;
      benchmark_mode?: "monthly_target" | "time_pace" | string;
    };
    prior_sales: { prior_wan: number; prior_yuan: string; delta_wan: number; delta_yuan: string; source: string };
    basket: {
      atv_yuan: number | null;
      prior_atv_yuan: number | null;
      atv_yoy_pct: number | null;
      upt: number | null;
      prior_upt: number | null;
      upt_yoy_pct: number | null;
    };
    orders_quality: {
      big_order_cnt: number;
      prior_big_order_cnt: number;
      big_order_yoy_pct: number | null;
      four_plus_rate_pct: number | null;
      prior_four_plus_rate_pct: number | null;
      four_plus_yoy_pct: number | null;
    };
    new_customer: { sales_wan: number; prior_sales_wan: number; yoy_pct: number | null; share_pct: number | null };
    old_customer: { sales_wan: number; prior_sales_wan: number; yoy_pct: number | null; share_pct: number | null };
  };
  rankings: {
    line: RankingItem[];
    supervisor: RankingItem[];
    brand: RankingItem[];
    biz_type: RankingItem[];
  };
  daily_trend: DailyTrendPoint[];
  weekly_wow?: WeeklyWowSummary;
  derived_columns?: DerivedColumnSpec[];
  store_rows: OverviewStoreRow[];
  caliber_notes: string[];
}

export interface OnlineStoreRow {
  store_name: string;
  supervisor: string;
  total_sales_wan: number;
  eeka_mall_qty: number;
  eeka_mall_sales_wan: number;
  eeka_mall_share_pct: number | null;
  brand_mall_qty: number;
  brand_mall_sales_wan: number;
  brand_mall_share_pct: number | null;
  new_member_paid_cnt: number;
  wecom_added_cum_cnt: number;
  wecom_added_period_cnt: number;
  wecom_rate_pct: number | null;
  exec_target_cnt: number;
  exec_done_cnt: number;
  exec_rate_pct: number | null;
  invite_target_cnt: number;
  invite_done_cnt: number;
  invite_rate_pct: number | null;
}

export interface OnlineSalesResponse {
  meta: DashboardMeta;
  kpis: {
    mall_sales: {
      total_wan: number;
      total_yuan: string;
      total_qty: number;
      share_of_total_sales_pct: number | null;
      prior_mall_wan: number;
      yoy_pct: number | null;
    };
    wecom: {
      active_mode: string;
      active_rate_pct: number | null;
      cumulative_rate_pct: number | null;
      period_rate_pct: number | null;
      new_member_paid_cnt: number;
      added_cum_cnt: number;
      added_period_cnt: number;
      unadded_cum_cnt: number;
      unadded_period_cnt: number;
    };
    task_exec: { rate_pct: number | null; target_cnt: number; done_cnt: number; pending_cnt: number };
    invite_maintenance: {
      rate_pct: number | null;
      target_cnt: number;
      done_cnt: number;
      pending_cnt: number;
      task_scope_label: string;
      selected_task_names: string[];
    };
  };
  mall_breakdown: {
    channels: {
      key: string;
      label: string;
      qty: number;
      sales_wan: number;
      mall_share_pct: number | null;
      total_sales_share_pct: number | null;
    }[];
    total: {
      qty: number;
      sales_wan: number;
      mall_share_pct: number | null;
      total_sales_share_pct: number | null;
    };
  };
  task_progress: { key: string; label: string; target_cnt: number; done_cnt: number; rate_pct: number | null }[];
  derived_columns?: DerivedColumnSpec[];
  store_rows: OnlineStoreRow[];
  caliber_notes: string[];
}

export interface MemberStructureStoreRow {
  store_name: string;
  supervisor: string;
  member_total: number;
  tier_black_gold: number;
  tier_gold: number;
  tier_silver: number;
  tier_points: number;
  gold_plus_cnt: number;
  gold_plus_buy_cnt: number;
  gold_plus_repurchase_rate_pct: number | null;
  gold_plus_contrib_wan: number;
  birthday_cnt: number;
  birthday_buy_cnt: number;
  birthday_repurchase_rate_pct: number | null;
  birthday_contrib_wan: number;
  seg_6a_cnt: number;
  seg_6a_buy_cnt: number;
  seg_6a_repurchase_rate_pct: number | null;
  seg_6a_contrib_wan: number;
}

export interface MemberStructureResponse {
  meta: DashboardMeta;
  kpis: {
    total_members: { count: number; buyer_ratio_pct: number | null; source: string };
    purchasing_members: { count: number; prior_count: number; yoy_pct: number | null; source: string };
    member_sales: { sales_wan: number; prior_sales_wan: number; yoy_pct: number | null; source: string };
    avg_contrib: { per_buyer_yuan: number | null; prior_per_buyer_yuan: number | null; yoy_pct: number | null };
    birthday: {
      source: string;
      count: number;
      count_4104_all: number;
      count_4302_active_dormant: number;
      repurchase_buyer_cnt: number;
      repurchase_rate_pct: number | null;
      prior_repurchase_rate_pct: number | null;
      repurchase_rate_yoy_pct: number | null;
      gold_birthday_count: number | null;
      gold_birthday_note: string;
    };
  };
  tier_distribution: {
    tier: string;
    member_cnt: number;
    member_share_pct: number | null;
    buyer_cnt: number;
    contrib_wan: number;
    prior_contrib_wan: number;
    yoy_pct: number | null;
  }[];
  duration_distribution: {
    bucket: string;
    label: string;
    member_cnt: number;
    member_share_pct: number | null;
    buyer_cnt: number;
    contrib_wan: number;
    prior_contrib_wan: number;
    yoy_pct: number | null;
  }[];
  store_rows: MemberStructureStoreRow[];
  derived_columns?: DerivedColumnSpec[];
  caliber_notes: string[];
}

export interface MemberAssetsStoreRow {
  store_name: string;
  supervisor: string;
  recharge_wan: number;
  pickup_wan: number;
  stored_balance_wan: number;
  points_gain_wan: number;
  points_used_wan: number;
  points_digestion_rate_pct: number | null;
  gift_opening_stock: number;
  gift_closing_stock: number;
  gift_redeemed_cnt: number;
  gift_usage_rate_pct: number | null;
  gift_driven_sales_wan: number;
}

export interface CouponCategoryItem {
  category: string;
  redeemed_cnt: number;
  prior_redeemed_cnt: number;
  redeemed_share_pct: number | null;
  redeemed_yoy_pct: number | null;
  coupon_amount_wan: number;
  driven_sales_wan: number;
  prior_driven_sales_wan: number;
  driven_share_pct: number | null;
  driven_yoy_pct: number | null;
  leverage_ratio: number | null;
}

export interface CouponRedemptionSummary {
  has_data: boolean;
  source: string;
  active_store_cnt: number;
  total_redeemed_cnt: number;
  prior_total_redeemed_cnt: number;
  redeemed_yoy_pct: number | null;
  total_coupon_amount_wan: number;
  prior_coupon_amount_wan: number;
  total_driven_sales_wan: number;
  prior_driven_sales_wan: number;
  driven_sales_yoy_pct: number | null;
  leverage_ratio: number | null;
  categories: CouponCategoryItem[];
}

export interface CouponIssuanceCategoryItem {
  category: string;
  issued_cnt: number;
  issued_amount_wan: number;
  redeemed_cnt: number;
  redemption_rate_pct: number | null;
  coupon_amount_wan: number;
  driven_sales_wan: number;
  prior_issued_cnt: number;
  prior_redeemed_cnt: number;
  prior_redemption_rate_pct: number | null;
  prior_driven_sales_wan: number;
  driven_yoy_pct: number | null;
}

export interface CouponIssuanceSummary {
  has_data: boolean;
  source: string;
  active_store_cnt: number;
  issued_cnt: number;
  issued_amount_wan: number;
  redeemed_cnt: number;
  redemption_rate_pct: number | null;
  coupon_amount_wan: number;
  driven_sales_wan: number;
  prior_issued_cnt: number;
  prior_redeemed_cnt: number;
  prior_redemption_rate_pct: number | null;
  redemption_rate_diff_pp: number | null;
  prior_driven_sales_wan: number;
  issued_yoy_pct: number | null;
  redeemed_yoy_pct: number | null;
  driven_yoy_pct: number | null;
  categories: CouponIssuanceCategoryItem[];
}

export interface MemberAssetsResponse {
  meta: DashboardMeta;
  kpis: {
    recharge: {
      amount_wan: number;
      amount_yuan?: string;
      prior_amount_wan: number;
      yoy_pct: number | null;
      ytd_wan?: number;
      ytd_yuan?: string;
      ytd_month_count?: number;
      ytd_months?: string[];
      source: string;
    };
    pickup: {
      amount_wan: number;
      amount_yuan?: string;
      ratio_to_recharge_pct: number | null;
      ytd_wan?: number;
      ytd_yuan?: string;
      ytd_month_count?: number;
      ytd_months?: string[];
      source: string;
    };
    stored_balance: { amount_wan: number; net_recharge_minus_pickup_wan: number; source: string };
    points_gain: { points: number; points_wan: number };
    points_used: { points: number; points_wan: number; total_deduct_points: number; total_deduct_wan: number };
    points_digestion: { rate_pct: number | null; mode: string; formula_note: string };
  };
  coupon_issuance?: CouponIssuanceSummary;
  gift_redemption: {
    opening_stock: number;
    closing_stock: number;
    redeemed_cnt: number;
    gift_order_cnt: number;
    store_net_order_cnt: number;
    gift_order_rate_pct: number | null;
    recipient_cnt: number;
    buyer_cnt: number;
    conversion_rate_pct: number | null;
    driven_sales_wan: number;
    source: string;
  };
  gold_birthday_gift: {
    is_reference_caliber: boolean;
    reference_label: string;
    recipient_cnt: number;
    buyer_cnt: number;
    conversion_rate_pct: number | null;
    driven_sales_wan: number;
    source: string;
  };
  coupon_redemption?: CouponRedemptionSummary;
  derived_columns?: DerivedColumnSpec[];
  store_rows: MemberAssetsStoreRow[];
  caliber_notes: string[];
}

export interface StoreDetailResponse {
  meta: DashboardMeta;
  profile: {
    store_name: string;
    store_code: string;
    supervisor: string;
    line: string;
    brand: string;
    brand_label: string;
    biz_type: string;
    store_level: string;
    is_closed: boolean;
  };
  overview: {
    sales_wan: number;
    target_wan: number;
    completion_rate_pct: number | null;
    prior_wan: number;
    yoy_pct: number | null;
    atv_yuan: number | null;
    upt: number | null;
    big_order_cnt: number;
    four_plus_rate_pct: number | null;
  };
  online: {
    mall_total_wan: number;
    mall_share_pct: number | null;
    eeka_mall_wan: number;
    brand_mall_wan: number;
    new_member_paid_cnt: number;
    wecom_mode?: string;
    wecom_added_cum_cnt: number;
    wecom_added_period_cnt: number;
    wecom_added_active_cnt?: number;
    wecom_cum_rate_pct: number | null;
    wecom_period_rate_pct?: number | null;
    wecom_active_rate_pct?: number | null;
    exec_rate_pct: number | null;
    invite_rate_pct: number | null;
  };
  members: {
    total_members: number;
    tiers: { tier: string; member_cnt: number; buyer_cnt: number; contrib_wan: number; yoy_pct: number | null }[];
    durations: { bucket: string; label: string; member_cnt: number; buyer_cnt: number; contrib_wan: number }[];
  };
  assets: {
    recharge_wan: number;
    pickup_wan: number;
    stored_balance_wan: number;
    points_gain_wan: number;
    points_used_wan: number;
    points_total_deduct_wan?: number;
    points_digestion_mode?: string;
    points_digestion_rate_pct: number | null;
    gift_redeemed_cnt: number;
    gift_usage_rate_pct: number | null;
    gift_driven_sales_wan: number;
  };
  daily_trend: DailyTrendPoint[];
}

export interface StoreOverrideRule {
  supervisor?: string | null;
  line_name?: string | null;
  brand_code?: string | null;
  biz_type?: string | null;
  is_closed?: boolean | null;
}

export interface RuleCaliberSwitches {
  prior_sales_source: "2101" | "4204";
  wecom_mode: "cumulative" | "period_new";
  birthday_source: "4104_all" | "4302_active_dormant";
  recharge_pickup_source: "pos_principal" | "cs_card";
  points_digestion_mode: "used_over_gain" | "total_deduct_over_gain";
  completion_benchmark_mode?: "monthly_target" | "time_pace";
  ec_invite_task_names: string[];
}

export interface RuleAlertThresholds {
  completion_good_pct: number | string;
  completion_warn_pct: number | string;
  yoy_warn_pct: number | string;
  wecom_warn_pct: number | string;
  task_exec_warn_pct: number | string;
  invite_warn_pct: number | string;
}

export interface RuleProfileConfig {
  brand_merge_map: Record<string, string>;
  line_brand_map: Record<string, string>;
  brand_labels: Record<string, string>;
  channel_rules: Record<string, string[]>;
  store_overrides: Record<string, StoreOverrideRule>;
  caliber: RuleCaliberSwitches;
  thresholds: RuleAlertThresholds;
}

export interface RuleProfileRecord {
  id: number;
  rule_type: string;
  name: string;
  rule_hash: string;
  is_active: boolean;
  updated_by: string;
  updated_at: string;
  store_override_count?: number;
  config: RuleProfileConfig;
}

export interface RuleStoreDimItem {
  store_name: string;
  store_code: string;
  sales_wan: number;
  target_wan: number;
  raw_supervisor: string;
  raw_line: string;
  raw_brand: string;
  raw_biz_type: string;
  raw_is_closed: boolean;
  effective_supervisor: string;
  effective_line: string;
  effective_brand: string;
  effective_biz_type: string;
  effective_is_closed: boolean;
  has_override: boolean;
  override: StoreOverrideRule | null;
}

export interface RuleStoresResponse {
  version_id: string;
  target_month: string;
  rule_id: number;
  rule_name: string;
  rule_hash: string;
  store_count: number;
  overridden_count: number;
  supervisors: string[];
  lines: string[];
  brands: string[];
  biz_types: string[];
  ec_all_task_names: string[];
  core_invite_tasks: string[];
  stores: RuleStoreDimItem[];
}

export interface RulePreviewMetricDiff {
  key: string;
  page: string;
  label: string;
  before: number | null;
  after: number | null;
  delta: number | null;
  unit: string;
  changed: boolean;
}

export interface RulePreviewRankingDiffItem {
  key: string;
  label: string;
  before_sales_wan: number;
  after_sales_wan: number;
  delta_sales_wan: number;
  before_rate_pct: number | null;
  after_rate_pct: number | null;
  before_store_count: number;
  after_store_count: number;
  changed: boolean;
}

export interface RulePreviewResponse {
  version_id: string;
  active_rule_hash: string;
  draft_rule_hash: string;
  changed_metric_count: number;
  overridden_store_count: number;
  metrics: RulePreviewMetricDiff[];
  ranking_diffs: {
    line: RulePreviewRankingDiffItem[];
    supervisor: RulePreviewRankingDiffItem[];
    brand: RulePreviewRankingDiffItem[];
  };
}

export interface LlmGatewayStatus {
  env: string;
  channel_label: string;
  model_name: string;
  base_url_host: string;
  configured: boolean;
  strict_inner_model_only: boolean;
  inner_host_allowed: boolean;
  pricing_unit: string;
  price_in_per_1m: string;
  price_out_per_1m: string;
  reasoning_effort?: string;
  config_source?: string;
  mode_hint: string;
}

export interface ModelConfigPreset {
  id: string;
  label: string;
  env: "prod" | "demo";
  base_url: string;
  model_name: string;
  timeout_sec: number;
  price_in_per_1m: string;
  price_out_per_1m: string;
  reasoning_effort: "" | "low" | "medium" | "high";
  is_default: boolean;
}

export interface ModelConfigView {
  source: "runtime_override" | "yaml_env" | string;
  env: "prod" | "demo";
  channel_label: string;
  base_url: string;
  model_name: string;
  api_key_env: string;
  timeout_sec: number;
  price_in_per_1m: string;
  price_out_per_1m: string;
  reasoning_effort: "" | "low" | "medium" | "high";
  has_api_key: boolean;
  api_key_source: "db_encrypted" | "env" | "none" | string;
  api_key_masked: string;
  configured: boolean;
  strict_inner_model_only: boolean;
  inner_host_allowed: boolean;
  mode_hint: string;
  updated_by: string;
  updated_at: string;
  can_manage: boolean;
  can_probe: boolean;
  presets: ModelConfigPreset[];
}

export interface ModelConfigUpdatePayload {
  env: "prod" | "demo";
  base_url: string;
  model_name: string;
  api_key?: string | null;
  clear_api_key?: boolean;
  timeout_sec: number;
  price_in_per_1m: number | string;
  price_out_per_1m: number | string;
  reasoning_effort: "" | "low" | "medium" | "high";
}

export interface ModelConfigProbePayload {
  env?: "prod" | "demo";
  base_url?: string;
  model_name?: string;
  api_key?: string | null;
  timeout_sec?: number;
  reasoning_effort?: "" | "low" | "medium" | "high";
}

export interface ModelConfigProbeResult {
  ok: boolean;
  env: string;
  channel_label: string;
  model_name: string;
  base_url_host: string;
  latency_ms: number;
  reply_preview: string;
  finish_reason?: string;
  reasoning_tokens?: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_rmb: string;
}

export interface FactEntry {
  fact_id: string;
  category: string;
  page: string;
  page_label: string;
  label: string;
  value: unknown;
  formatted: string;
  unit: string;
  scope: string;
}

export interface AnomalyItem {
  anomaly_id: string;
  severity: "red" | "amber" | "green";
  page: string;
  page_label: string;
  dimension: string;
  target_name: string;
  metric_label: string;
  actual_text: string;
  threshold_text: string;
  fact_id: string;
  summary: string;
  suggested_action: string;
}

export interface FactBundle {
  schema_version: string;
  scope: {
    scope_label: string;
    line: string;
    supervisor: string;
    brand: string;
    biz_type: string;
    hide_closed_zero: boolean;
    scope_supervisors: string[];
  };
  meta: {
    version_id: string;
    title: string;
    region: string;
    target_month: string;
    period_start: string;
    period_end: string;
    rule_name: string;
    rule_hash: string;
    matched_store_count: number;
  };
  thresholds: Record<string, string>;
  anomaly_counts: { red: number; amber: number; green: number; total: number };
  facts: FactEntry[];
  fact_map: Record<string, FactEntry>;
  caliber_notes: string[];
}

export interface AiBriefStructured {
  headline: string;
  executive_summary: string;
  highlights: { title: string; detail: string; fact_ids: string[] }[];
  risks: {
    title: string;
    detail: string;
    priority: "high" | "medium" | "low";
    fact_ids: string[];
    anomaly_ids: string[];
  }[];
  action_plan: { owner_role: string; action: string; expected_impact: string; fact_ids: string[] }[];
}

export interface FactVerification {
  passed: boolean;
  referenced_fact_ids: string[];
  invalid_fact_ids: string[];
  checked_numbers_count: number;
  unverified_numbers: string[];
  verified_facts: {
    fact_id: string;
    label: string;
    formatted: string;
    page_label: string;
    scope: string;
  }[];
}

export interface AiBriefReport {
  id: number;
  version_id: string;
  rule_hash: string;
  filter_hash: string;
  filter_summary: {
    scope_label: string;
    line: string;
    supervisor: string;
    brand: string;
    biz_type: string;
    hide_closed_zero: boolean;
    scope_supervisors: string[];
  };
  generation_mode: "llm" | "deterministic" | "deterministic_fallback" | string;
  fallback_reason: string;
  model_name: string;
  prompt_tokens: number;
  completion_tokens: number;
  cost_rmb: string;
  created_by: string;
  created_at: string;
  anomaly_counts: { red: number; amber: number; green: number; total: number };
  headline: string;
  fact_verification_passed: boolean;
  structured_brief?: AiBriefStructured;
  fact_verification?: FactVerification;
  fact_bundle?: FactBundle;
  anomalies?: AnomalyItem[];
  summary_markdown?: string;
}

export interface AiBriefCurrentResponse {
  has_report: boolean;
  cached: boolean;
  llm_status: LlmGatewayStatus;
  scan?: {
    version_id: string;
    rule_hash: string;
    filter_hash: string;
    filter_summary: AiBriefReport["filter_summary"];
    fact_bundle: FactBundle;
    anomalies: AnomalyItem[];
  };
  report: AiBriefReport | null;
}

export type HighlightOp = "lt" | "lte" | "gt" | "gte" | "eq";
export type HighlightTone = "warn" | "good" | "accent";

export interface ViewHighlightRule {
  field: string;
  op: HighlightOp;
  value: number;
  label: string;
  tone: HighlightTone;
}

export interface ViewPatchSpec {
  target_page: DashboardPageKey | null;
  reset_filters: boolean;
  line: string | null;
  supervisor: string | null;
  brand: string | null;
  biz_type: string | null;
  hide_closed_zero: boolean | null;
  keyword: string | null;
  sort_by: string | null;
  sort_asc: boolean | null;
  highlight: ViewHighlightRule | null;
  top_n: number | null;
  explanation: string;
}

export interface NLViewPatchResponse {
  effective_page: DashboardPageKey;
  patch: ViewPatchSpec;
  explanation: string;
  warnings: string[];
  scope_blocked: boolean;
  parse_mode: "llm" | "deterministic" | "deterministic_fallback" | string;
  fallback_reason: string;
  model_name: string;
  prompt_tokens: number;
  completion_tokens: number;
  cost_rmb: string;
}

export interface SavedViewSpec {
  line: string;
  supervisor: string;
  brand: string;
  biz_type: string;
  hide_closed_zero: boolean;
  keyword: string;
  sort_by: string;
  sort_asc: boolean;
  highlight: ViewHighlightRule | null;
  top_n: number | null;
  description: string;
}

export interface SavedViewRecord {
  id: number;
  name: string;
  page_key: DashboardPageKey;
  page_label: string;
  owner_username: string;
  is_shared: boolean;
  is_owner: boolean;
  can_edit: boolean;
  can_delete: boolean;
  view_spec: SavedViewSpec;
  created_at: string;
}

export interface DerivedColumnSpec {
  key: string;
  label: string;
  expression: string;
  unit: string;
  digits: number;
  is_shared?: boolean;
}

export interface PageReportLayout {
  hidden_columns: string[];
  column_order: string[];
  derived_columns: DerivedColumnSpec[];
}

export interface BuiltinColumnMeta {
  key: string;
  label: string;
  locked: boolean;
}

export interface FormulaVariableMeta {
  key: string;
  label: string;
}

export interface FormulaExampleItem {
  key: string;
  label: string;
  expression: string;
  unit: string;
  digits: number;
}

export interface ReportLayoutPayload {
  personal: Record<DashboardPageKey, PageReportLayout>;
  shared_derived: Record<DashboardPageKey, DerivedColumnSpec[]>;
  effective_derived: Record<DashboardPageKey, DerivedColumnSpec[]>;
  builtin_columns: Record<DashboardPageKey, BuiltinColumnMeta[]>;
  formula_variables: Record<DashboardPageKey, FormulaVariableMeta[]>;
  formula_examples: Record<DashboardPageKey, FormulaExampleItem[]>;
  can_manage_shared: boolean;
}

export interface FormulaValidateResponse {
  valid: boolean;
  page: DashboardPageKey;
  expression: string;
  referenced_columns: string[];
  samples: { store_name: string; supervisor: string; value: number | null }[];
}

export interface AdminUserRecord {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  scope_supervisors: string[];
  is_active: boolean;
  created_at: string;
}

export interface AdminUserCreatePayload {
  username: string;
  display_name: string;
  password: string;
  role: UserRole;
  scope_supervisors: string[];
  is_active?: boolean;
}

export interface AdminUserUpdatePayload {
  display_name?: string;
  role?: UserRole;
  scope_supervisors?: string[];
  is_active?: boolean;
  new_password?: string | null;
}

export interface AutoSyncConfig {
  enabled: boolean;
  interval_minutes: number;
  area_code: string;
  connection_name: string | null;
  schedule_window: "all_day" | "work_hours";
  work_start_hour: number;
  work_end_hour: number;
}

export interface AutoSyncState {
  last_run_at: string;
  last_result:
    | "idle"
    | "new_snapshot"
    | "up_to_date"
    | "partial_blocked"
    | "skipped_window"
    | "no_connection"
    | "error"
    | string;
  last_summary: string;
  last_error: string;
  last_job_id: string;
  last_version_id: string;
  next_run_at: string;
  is_running_now: boolean;
  total_runs: number;
  total_synced_new: number;
}

export interface AutoSyncStatusResponse {
  config: AutoSyncConfig;
  state: AutoSyncState;
  scheduler_running: boolean;
  background_enabled: boolean;
  updated_by: string;
  updated_at: string;
  can_manage: boolean;
  can_trigger: boolean;
}

export interface AutoSyncRunNowResponse {
  run: {
    result: string;
    summary: string;
    idempotent_reused: boolean;
    version_id: string;
    job_id: string;
    ran_at: string;
    error?: string;
  };
  status: AutoSyncStatusResponse;
}

export interface MultiMonthOption {
  month: string;
  version_id: string;
  title: string;
  period_start: string;
  period_end: string;
  is_active: boolean;
  parsed_ok_count: number;
}

export interface MultiMonthPoint {
  month: string;
  version_id: string;
  version_title: string;
  period_start: string;
  period_end: string;
  matched_store_count: number;
  sales_wan: number;
  target_wan: number;
  completion_rate_pct: number | null;
  prior_sales_wan: number;
  sales_yoy_pct: number | null;
  sales_mom_pct: number | null;
  completion_mom_pp: number | null;
  mall_sales_wan: number;
  eeka_mall_wan: number;
  brand_mall_wan: number;
  mall_share_pct: number | null;
  mall_yoy_pct: number | null;
  mall_mom_pct: number | null;
  wecom_rate_pct: number | null;
  wecom_mom_pp: number | null;
  task_exec_rate_pct: number | null;
  invite_rate_pct: number | null;
  total_members: number;
  purchasing_members: number;
  member_sales_wan: number;
  recharge_wan: number;
  recharge_mom_pct: number | null;
  pickup_wan: number;
  stored_balance_wan: number;
  points_digestion_rate_pct: number | null;
  points_digestion_mom_pp: number | null;
  gift_driven_sales_wan: number;
  coupon_driven_sales_wan: number;
}

export interface MultiMonthTrendResponse {
  meta: {
    selected_months: string[];
    month_count: number;
    matched_store_count: number;
    filters: {
      line: string | null;
      supervisor: string | null;
      brand: string | null;
      biz_type: string | null;
      hide_closed_zero: boolean;
    };
    scope_supervisors: string[];
  };
  available_months: MultiMonthOption[];
  summary: {
    month_count: number;
    is_single_month: boolean;
    single_month_hint: string;
    latest_month: string;
    prev_month: string | null;
    latest_sales_wan: number;
    latest_sales_mom_pct: number | null;
    latest_sales_yoy_pct: number | null;
    latest_completion_rate_pct: number | null;
    latest_completion_mom_pp: number | null;
    latest_mall_wan: number;
    latest_mall_mom_pct: number | null;
    latest_mall_share_pct: number | null;
    cumulative_sales_wan: number;
    avg_monthly_sales_wan: number;
  };
  series: MultiMonthPoint[];
  caliber_notes: string[];
}

export interface BatchSyncItemRequest {
  job_id: string;
  target_month: string;
  area_code?: string | null;
}

export interface BatchSyncStartPayload {
  items: BatchSyncItemRequest[];
  keep_active?: boolean;
  connection_name?: string | null;
}

export interface BatchSyncItemState {
  job_id: string;
  target_month: string;
  area_code: string;
  status: "pending" | "running" | "synced" | "reused" | "blocked" | "failed" | string;
  version_id: string;
  parsed_ok_count: number;
  file_count: number;
  is_active: boolean;
  elapsed_ms: number;
  message: string;
}

export interface BatchSyncStatusResponse {
  task_id: string;
  status: "idle" | "running" | "completed" | "failed" | string;
  total: number;
  completed_count: number;
  success_count: number;
  reused_count: number;
  failed_count: number;
  current_month: string;
  current_job_id: string;
  keep_active: boolean;
  connection_name: string;
  started_by: string;
  started_at: string;
  updated_at: string;
  finished_at: string;
  summary_text: string;
  items: BatchSyncItemState[];
}
