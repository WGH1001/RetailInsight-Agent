# -*- coding: utf-8 -*-
"""R06 · AI 经营简报与重点关注清单服务（FactBundle 约束、fact_id 确定性数值核验、无 Key 优雅降级与缓存审计）。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
import re
import time
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.anomaly_detector import build_fact_bundle_and_anomalies
from core.db_models import AiReportORM, AuditLogORM
from core.llm_gateway import (
    InnerModelHostForbiddenError,
    LLMGateway,
    LLMGatewayError,
    LLMNotConfiguredError,
    StructuredRepairError,
)
from core.metrics_engine import DashboardFilter, MetricsEngine, MetricsNotFoundError
from core.rules_store import RuleStore
from core.time_utils import format_cn_display, format_cn_iso, now_cn


class AiBriefError(RuntimeError):
    """经营简报服务异常。"""


class AiBriefNotFoundError(LookupError):
    """指定历史简报不存在。"""


class BriefPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=80)
    detail: str = Field(min_length=1, max_length=400)
    fact_ids: list[str] = Field(default_factory=list, max_length=8)


class BriefRiskPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=80)
    detail: str = Field(min_length=1, max_length=400)
    priority: Literal["high", "medium", "low"] = "high"
    fact_ids: list[str] = Field(default_factory=list, max_length=8)
    anomaly_ids: list[str] = Field(default_factory=list, max_length=8)


class BriefActionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_role: str = Field(min_length=1, max_length=48)
    action: str = Field(min_length=1, max_length=320)
    expected_impact: str = Field(default="", max_length=200)
    fact_ids: list[str] = Field(default_factory=list, max_length=8)


class AiBriefStructured(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(min_length=1, max_length=140)
    executive_summary: str = Field(min_length=1, max_length=900)
    highlights: list[BriefPoint] = Field(default_factory=list, max_length=6)
    risks: list[BriefRiskPoint] = Field(default_factory=list, max_length=8)
    action_plan: list[BriefActionItem] = Field(default_factory=list, max_length=6)


_FACT_ID_INLINE_RE = re.compile(r"\b(F\d{3})\b")
_FACT_ID_PAREN_RE = re.compile(r"\s*[（(]\s*(?:\[?(?:F|ANM)\d{2,4}\]?[\s、,，/]+)*\[?(?:F|ANM)\d{2,4}\]?\s*[）)]")
_FACT_ID_BRACKET_RE = re.compile(r"\s*\[\s*(?:F|ANM)\d{2,4}(?:[\s、,，/]+(?:F|ANM)\d{2,4})*\s*\]")
_SPACE_BEFORE_CN_PUNCT_RE = re.compile(r"[ \t]+([，。；：！？、）】])")
_SPACE_AFTER_CN_OPEN_RE = re.compile(r"([（【])[ \t]+")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_UNIT_NUMBER_RE = re.compile(r"([+\-−]?\d+(?:,\d{3})*(?:\.\d+)?)\s*(万元|万分|万|%|人|件|笔|元)")
_BARE_NUMBER_RE = re.compile(r"[+\-−]?\d+(?:,\d{3})*(?:\.\d+)?")
_INVALID_FILENAME_CHARS_RE = re.compile(r'[:\\/*?"<>|]+')


def strip_inline_fact_ids(text: str) -> str:
    """剔除展示正文中的 [F001]、[ANM001]、(F001 / ANM002) 等内部事实与异常编号，保持业务中文流畅自然。"""
    if not text:
        return ""
    out = _FACT_ID_PAREN_RE.sub("", str(text))
    out = _FACT_ID_BRACKET_RE.sub("", out)
    out = _SPACE_BEFORE_CN_PUNCT_RE.sub(r"\1", out)
    out = _SPACE_AFTER_CN_OPEN_RE.sub(r"\1", out)
    out = _MULTI_SPACE_RE.sub(" ", out)
    return out.strip()


def _strip_fact_ids_from_markdown_prose(md_text: str) -> str:
    """仅清洗简报正文段落（## 四、 之前）的内部事实编号，完整保留底部异常明细与事实核对附录供审计。"""
    if not md_text:
        return ""
    marker = "\n## 四、"
    idx = md_text.find(marker)
    if idx < 0:
        prose_lines = [strip_inline_fact_ids(ln) if ln.strip() else "" for ln in md_text.splitlines()]
        return "\n".join(prose_lines) + ("\n" if md_text.endswith("\n") else "")
    prose = md_text[:idx]
    appendix = md_text[idx:]
    cleaned_lines = [strip_inline_fact_ids(ln) if ln.strip() else "" for ln in prose.splitlines()]
    return "\n".join(cleaned_lines) + appendix


def _sanitize_filename_segment(raw: str, fallback: str) -> str:
    cleaned = _INVALID_FILENAME_CHARS_RE.sub("_", str(raw or "")).replace(" ", "")
    cleaned = re.sub(r"_+", "_", cleaned).strip("._")
    return cleaned or fallback


def _extract_numeric_pool(fact_bundle: Mapping[str, Any], anomalies: Sequence[Mapping[str, Any]]) -> list[float]:
    pool: set[float] = set()

    def _collect_from_str(txt: str) -> None:
        for m in _BARE_NUMBER_RE.finditer(txt):
            clean = m.group(0).replace(",", "").replace("−", "-")
            try:
                v = float(clean)
                pool.add(v)
                pool.add(abs(v))
            except ValueError:
                pass

    for entry in fact_bundle.get("facts") or []:
        val = entry.get("value")
        if isinstance(val, (int, float)):
            pool.add(float(val))
            pool.add(abs(float(val)))
        _collect_from_str(str(entry.get("formatted") or ""))

    for val in (fact_bundle.get("thresholds") or {}).values():
        _collect_from_str(str(val))
    for val in (fact_bundle.get("anomaly_counts") or {}).values():
        if isinstance(val, (int, float)):
            pool.add(float(val))
    matched = (fact_bundle.get("meta") or {}).get("matched_store_count")
    if isinstance(matched, (int, float)):
        pool.add(float(matched))

    for anm in anomalies:
        _collect_from_str(str(anm.get("actual_text") or ""))
        _collect_from_str(str(anm.get("threshold_text") or ""))
        _collect_from_str(str(anm.get("summary") or ""))

    return sorted(pool)


def verify_brief_facts(
    brief: AiBriefStructured,
    fact_bundle: Mapping[str, Any],
    anomalies: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """对简报引用的 fact_id 与带单位数值执行 100% 确定性核验，拦截编造数字与悬空引用。"""
    fact_map: Mapping[str, Any] = fact_bundle.get("fact_map") or {}
    referenced_ids: list[str] = []
    texts: list[str] = [brief.headline, brief.executive_summary]

    def _collect_ids(ids: Sequence[str], text: str) -> None:
        for fid in ids:
            clean = str(fid).strip().upper()
            if clean and clean not in referenced_ids:
                referenced_ids.append(clean)
        for m in _FACT_ID_INLINE_RE.finditer(text or ""):
            fid = m.group(1).upper()
            if fid not in referenced_ids:
                referenced_ids.append(fid)

    _collect_ids([], brief.headline)
    _collect_ids([], brief.executive_summary)
    for h in brief.highlights:
        texts.extend([h.title, h.detail])
        _collect_ids(h.fact_ids, f"{h.title} {h.detail}")
    for r in brief.risks:
        texts.extend([r.title, r.detail])
        _collect_ids(r.fact_ids, f"{r.title} {r.detail}")
    for a in brief.action_plan:
        texts.extend([a.action, a.expected_impact])
        _collect_ids(a.fact_ids, f"{a.action} {a.expected_impact}")

    invalid_fact_ids = [fid for fid in referenced_ids if fid not in fact_map]
    verified_facts = [
        {
            "fact_id": fid,
            "label": fact_map[fid]["label"],
            "formatted": fact_map[fid]["formatted"],
            "page_label": fact_map[fid].get("page_label", ""),
            "scope": fact_map[fid].get("scope", ""),
        }
        for fid in referenced_ids
        if fid in fact_map
    ]

    pool = _extract_numeric_pool(fact_bundle, anomalies)
    checked_count = 0
    unverified_numbers: list[str] = []
    # 业务常见固定名词数字（如 5千+大单、30天降级、7天提醒、6A）不误判为指标幻觉
    benign_phrases = ("30天", "7天", "5千+", "400天", "24表", "4页", "13类", "5类")

    for txt in texts:
        scrubbed = txt
        for bp in benign_phrases:
            scrubbed = scrubbed.replace(bp, "")
        for m in _UNIT_NUMBER_RE.finditer(scrubbed):
            raw_num = m.group(1).replace(",", "").replace("−", "-")
            unit = m.group(2)
            token_str = f"{m.group(1)}{unit}"
            try:
                num_val = float(raw_num)
            except ValueError:
                continue
            checked_count += 1
            tol = max(0.06, abs(num_val) * 0.0025)
            matched = any(abs(num_val - pv) <= tol or abs(abs(num_val) - abs(pv)) <= tol for pv in pool)
            if not matched and token_str not in unverified_numbers:
                unverified_numbers.append(token_str)

    passed = len(invalid_fact_ids) == 0 and len(unverified_numbers) == 0
    return {
        "passed": passed,
        "referenced_fact_ids": referenced_ids,
        "invalid_fact_ids": invalid_fact_ids,
        "checked_numbers_count": checked_count,
        "unverified_numbers": unverified_numbers,
        "verified_facts": verified_facts,
    }


def build_deterministic_brief(
    fact_bundle: Mapping[str, Any],
    anomalies: Sequence[Mapping[str, Any]],
) -> AiBriefStructured:
    """无 LLM 密钥 / 快速规则模式 / 网关降级时，基于 FactBundle 与异常清单 100% 确定性生成高可读性经营简报。"""
    fmap: Mapping[str, Any] = fact_bundle.get("fact_map") or {}
    kf: Mapping[str, str] = fact_bundle.get("key_fact_ids") or {}
    meta = fact_bundle.get("meta") or {}
    scope_label = (fact_bundle.get("scope") or {}).get("scope_label") or meta.get("region") or "当前范围"
    counts = fact_bundle.get("anomaly_counts") or {"red": 0, "amber": 0, "green": 0}

    def _f(key: str) -> str:
        fid = kf.get(key, "")
        return str((fmap.get(fid) or {}).get("formatted") or "—")

    def _id(key: str) -> str:
        return kf.get(key, "")

    period_txt = (
        f"{meta.get('period_start')}～{meta.get('period_end')}"
        if meta.get("period_start") and meta.get("period_end")
        else (meta.get("target_month") or "当期")
    )

    red_items = [a for a in anomalies if a.get("severity") == "red"]
    amber_items = [a for a in anomalies if a.get("severity") == "amber"]
    green_items = [a for a in anomalies if a.get("severity") == "green"]

    if counts.get("red", 0) > 0:
        headline = f"{scope_label}阶段达成{_f('sales')}（完成率{_f('completion')}），检出{counts['red']}项红灯预警需重点攻坚"
    elif counts.get("amber", 0) > 0:
        headline = f"{scope_label}阶段达成{_f('sales')}（完成率{_f('completion')}），整体平稳并有{counts['amber']}项指标待优化"
    else:
        headline = f"{scope_label}阶段达成{_f('sales')}（完成率{_f('completion')}），各项核心经营指标表现稳健"

    summary_parts = [
        f"本周期（{period_txt}）{scope_label}共覆盖 {meta.get('matched_store_count', 0)} 家门店：",
        f"全渠道累计销售达成 {_f('sales')} [{_id('sales')}]，对比销售目标 {_f('target')} [{_id('target')}] 完成率为 {_f('completion')} [{_id('completion')}]，销售同比 {_f('yoy')} [{_id('yoy')}]；",
        f"线上双商城达成 {_f('mall_sales')} [{_id('mall_sales')}]（同比 {_f('mall_yoy')} [{_id('mall_yoy')}]），企微添加率 {_f('wecom')} [{_id('wecom')}]，朋友圈/群发任务执行率 {_f('task_exec')} [{_id('task_exec')}]，核心邀约维护率 {_f('invite')} [{_id('invite')}]；",
        f"会员与资产方面，全量会员 {_f('member_total')} [{_id('member_total')}]，有消费会员 {_f('member_buyers')} [{_id('member_buyers')}]，储值充值 {_f('recharge')} [{_id('recharge')}]，积分消化率 {_f('points_digestion')} [{_id('points_digestion')}]，礼品领礼购买转化率 {_f('gift_conversion')} [{_id('gift_conversion')}]。",
    ]
    executive_summary = "".join(summary_parts)

    highlights: list[BriefPoint] = []
    for g in green_items[:4]:
        highlights.append(
            BriefPoint(
                title=f"{g['target_name']} · {g['metric_label']}表现亮眼",
                detail=f"{g['summary']} [{g['fact_id']}]",
                fact_ids=[g["fact_id"]],
            )
        )
    if not highlights:
        highlights.append(
            BriefPoint(
                title="双商城与礼品转化表现稳定",
                detail=f"双商城达成 {_f('mall_sales')} [{_id('mall_sales')}]，礼品领礼购买转化率 {_f('gift_conversion')} [{_id('gift_conversion')}]。",
                fact_ids=[fid for fid in (_id("mall_sales"), _id("gift_conversion")) if fid],
            )
        )

    risks: list[BriefRiskPoint] = []
    for item in (red_items + amber_items)[:6]:
        prio: Literal["high", "medium", "low"] = "high" if item["severity"] == "red" else "medium"
        risks.append(
            BriefRiskPoint(
                title=f"{item['target_name']} · {item['metric_label']}（{item['actual_text']}）",
                detail=f"{item['summary']} [{item['fact_id']}]",
                priority=prio,
                fact_ids=[item["fact_id"]],
                anomaly_ids=[item["anomaly_id"]],
            )
        )

    action_plan: list[BriefActionItem] = []
    if red_items:
        top_r = red_items[0]
        action_plan.append(
            BriefActionItem(
                owner_role="区域总 / 运营负责人",
                action=f"针对「{top_r['target_name']}」等红灯目标缺口项建立日度跟进表：{top_r['suggested_action']}",
                expected_impact="收窄滞后门店目标缺口，拉动整体完成率回升",
                fact_ids=[top_r["fact_id"]],
            )
        )
    online_warns = [a for a in (red_items + amber_items) if a["page"] == "online_sales"]
    if online_warns:
        ow = online_warns[0]
        action_plan.append(
            BriefActionItem(
                owner_role="线上运营 / 店长",
                action=f"围绕「{ow['metric_label']}」短板定向补差：{ow['suggested_action']}",
                expected_impact="提升企微沉淀与 EC 邀约任务闭环率，放大双商城贡献",
                fact_ids=[ow["fact_id"]],
            )
        )
    asset_warns = [a for a in (red_items + amber_items) if a["page"] in ("member_structure", "member_assets")]
    if asset_warns:
        aw = asset_warns[0]
        action_plan.append(
            BriefActionItem(
                owner_role="会员运营 / 导购团队",
                action=f"围绕「{aw['metric_label']}」推进老客与资产激活：{aw['suggested_action']}",
                expected_impact="提高金卡/生日客群复购率与储值/积分/礼品转化效能",
                fact_ids=[aw["fact_id"]],
            )
        )
    if not action_plan:
        action_plan.append(
            BriefActionItem(
                owner_role="运营负责人",
                action="保持当前销售与会员维护节奏，沉淀标杆门店案例在区内复制推广。",
                expected_impact="巩固目标达成优势，提升区域整体连带与复购水平",
                fact_ids=[fid for fid in (_id("completion"), _id("sales")) if fid],
            )
        )

    return AiBriefStructured(
        headline=headline[:140],
        executive_summary=executive_summary[:900],
        highlights=highlights,
        risks=risks,
        action_plan=action_plan,
    )


def render_brief_markdown(
    *,
    brief: AiBriefStructured,
    fact_bundle: Mapping[str, Any],
    anomalies: Sequence[Mapping[str, Any]],
    fact_verification: Mapping[str, Any],
    generation_mode: str,
    model_name: str,
    created_at_cn: str,
) -> str:
    meta = fact_bundle.get("meta") or {}
    scope_label = (fact_bundle.get("scope") or {}).get("scope_label") or meta.get("region") or "当前范围"
    mode_label = "AI 智能归纳（确定性事实约束）" if generation_mode == "llm" else "确定性规则引擎直出"
    lines: list[str] = [
        f"# 零售经营阶段简报 · {scope_label}",
        "",
        f"- **统计周期**：{meta.get('target_month') or ''}（{meta.get('period_start') or ''} ～ {meta.get('period_end') or ''}）",
        f"- **数据版本**：`{meta.get('version_id') or ''}` · 规则方案：{meta.get('rule_name') or ''}",
        f"- **生成时间（北京时间）**：{created_at_cn}",
        f"- **生成方式**：{mode_label}（{model_name}） · 事实核验：{'通过' if fact_verification.get('passed') else '含待复核项'}",
        "",
        f"## 核心结论：{strip_inline_fact_ids(brief.headline)}",
        "",
        strip_inline_fact_ids(brief.executive_summary),
        "",
        "## 一、经营亮点",
        "",
    ]
    for idx, h in enumerate(brief.highlights, start=1):
        lines.append(f"{idx}. **{strip_inline_fact_ids(h.title)}**：{strip_inline_fact_ids(h.detail)}")

    lines.extend(["", "## 二、重点关注与风险预警", ""])
    if brief.risks:
        prio_map = {"high": "红灯高优", "medium": "黄灯关注", "low": "一般提醒"}
        for idx, r in enumerate(brief.risks, start=1):
            lines.append(
                f"{idx}. **[{prio_map.get(r.priority, r.priority)}] {strip_inline_fact_ids(r.title)}**："
                f"{strip_inline_fact_ids(r.detail)}"
            )
    else:
        lines.append("- 当前筛选范围内未触发红黄灯重点异常。")

    lines.extend(["", "## 三、建议落地行动", ""])
    for idx, a in enumerate(brief.action_plan, start=1):
        clean_imp = strip_inline_fact_ids(a.expected_impact)
        imp = f"（预期效果：{clean_imp}）" if clean_imp else ""
        lines.append(f"{idx}. **[{a.owner_role}]** {strip_inline_fact_ids(a.action)}{imp}")

    lines.extend(["", "## 四、确定性异常扫描明细", "", "| 编号 | 级别 | 板块 | 对象 | 指标 | 实测值 | 阈值 | 事实锚点 |", "|---|---|---|---|---|---|---|---|"])
    sev_cn = {"red": "红灯预警", "amber": "黄灯关注", "green": "绿灯亮点"}
    for anm in anomalies:
        lines.append(
            f"| {anm['anomaly_id']} | {sev_cn.get(anm['severity'], anm['severity'])} | {anm['page_label']} | "
            f"{anm['target_name']} | {anm['metric_label']} | {anm['actual_text']} | {anm['threshold_text']} | `{anm['fact_id']}` |"
        )

    vf = fact_verification.get("verified_facts") or []
    if vf:
        lines.extend(["", "## 五、引用事实核对附录（确定性核算底数）", ""])
        for item in vf:
            lines.append(f"- `{item['fact_id']}` **{item['label']}**（{item['scope']}）：{item['formatted']}")

    lines.extend(["", "> 声明：所有指标均由确定性核算引擎基于脱敏数据精确计算并经事实核验。"])
    return "\n".join(lines) + "\n"


def _compute_filter_summary_and_hash(flt: DashboardFilter, region_name: str) -> tuple[dict[str, Any], str]:
    parts: list[str] = []
    if flt.line:
        parts.append(f"{flt.line}组")
    if flt.supervisor:
        parts.append(f"负责人:{flt.supervisor}")
    if flt.brand:
        parts.append(f"品牌:{flt.brand}")
    if flt.biz_type:
        parts.append(f"业态:{flt.biz_type}")
    if flt.scope_supervisors:
        parts.append(f"权限范围:{','.join(sorted(flt.scope_supervisors))}")
    scope_label = " · ".join(parts) if parts else f"{region_name}全区"

    summary = {
        "scope_label": scope_label,
        "line": flt.line or "",
        "supervisor": flt.supervisor or "",
        "brand": flt.brand or "",
        "biz_type": flt.biz_type or "",
        "hide_closed_zero": bool(flt.hide_closed_zero),
        "scope_supervisors": sorted(flt.scope_supervisors),
    }
    canon = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fhash = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24]
    return summary, fhash


def _build_llm_messages(fact_bundle: Mapping[str, Any], anomalies: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    compact_facts = [
        {
            "fact_id": e["fact_id"],
            "page": e["page_label"],
            "scope": e["scope"],
            "label": e["label"],
            "formatted": e["formatted"],
        }
        for e in (fact_bundle.get("facts") or [])
    ]
    compact_anomalies = [
        {
            "anomaly_id": a["anomaly_id"],
            "severity": a["severity"],
            "page": a["page_label"],
            "target": a["target_name"],
            "metric": a["metric_label"],
            "actual": a["actual_text"],
            "threshold": a["threshold_text"],
            "fact_id": a["fact_id"],
            "summary": a["summary"],
        }
        for a in anomalies
    ]
    payload = {
        "scope": fact_bundle.get("scope"),
        "meta": fact_bundle.get("meta"),
        "anomaly_counts": fact_bundle.get("anomaly_counts"),
        "facts": compact_facts,
        "anomalies": compact_anomalies,
    }
    sys_prompt = (
        "你是资深服装零售经营分析顾问，请严格基于提供的确定性 FactBundle 与异常扫描清单撰写阶段经营简报。\n"
        "【硬性红线（违反即判无效）】：\n"
        "1. 严禁自行做任何加减乘除、严禁编造或推算 FactBundle 之外的任何数字；\n"
        "2. 正文与要点中提及的每一个指标数值必须与 FactBundle/anomalies 逐字一致，并标注对应的 fact_id（例如 F001、F003）；\n"
        "3. 严禁输出顾客手机号/姓名等任何个人隐私；称谓统一使用「运营负责人」（不要写“督导”）；\n"
        "4. 仅输出符合以下结构的合法 JSON 对象（不要输出多余字段或 Markdown 代码块之外的说明）：\n"
        "{\n"
        '  "headline": "一句话阶段经营核心定调（不超过80字）",\n'
        '  "executive_summary": "200-350字阶段经营总览，串联达成/完成率/同比/线上双商城/会员与资产重点，附 [Fxxx] 锚点",\n'
        '  "highlights": [{"title": "亮点标题", "detail": "含精确数字与[Fxxx]锚点的亮点说明", "fact_ids": ["F001"]}],\n'
        '  "risks": [{"title": "风险标题", "detail": "含精确数字与[Fxxx]锚点的风险说明", "priority": "high|medium|low", "fact_ids": ["F003"], "anomaly_ids": ["ANM001"]}],\n'
        '  "action_plan": [{"owner_role": "责任角色", "action": "具体可落地动作", "expected_impact": "预期效果", "fact_ids": ["F003"]}]\n'
        "}"
    )
    user_prompt = "以下为本次筛选范围的 100% 确定性 FactBundle 与异常扫描结果（JSON）：\n" + json.dumps(
        payload, ensure_ascii=False
    )
    return [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_prompt},
    ]


class AiBriefService:
    """R06 · 经营简报与确定性异常扫描编排服务（复用 AiReportORM 与 AuditLogORM，零表结构变更）。"""

    def __init__(
        self,
        *,
        engine: Engine,
        metrics_engine: MetricsEngine,
        rule_store: RuleStore,
        llm_gateway: LLMGateway,
    ) -> None:
        self.engine = engine
        self.metrics_engine = metrics_engine
        self.rule_store = rule_store
        self.llm_gateway = llm_gateway

    def get_llm_status(self) -> dict[str, Any]:
        return self.llm_gateway.get_status()

    def _compute_deterministic_inputs(
        self,
        flt: DashboardFilter,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], str, str, str, dict[str, Any]]:
        overview = self.metrics_engine.get_overview(flt)
        online = self.metrics_engine.get_online_sales(flt)
        member_struct = self.metrics_engine.get_member_structure(flt)
        member_assets = self.metrics_engine.get_member_assets(flt)

        _rid, _rname, rule_cfg = self.rule_store.get_active_profile()
        meta = overview.get("meta") or {}
        version_id = str(meta.get("version_id") or "")
        rule_hash = str(meta.get("rule_hash") or rule_cfg.compute_rule_hash())
        filter_summary, filter_hash = _compute_filter_summary_and_hash(
            flt, region_name=str(meta.get("region") or "东北区域")
        )
        fact_bundle, anomalies = build_fact_bundle_and_anomalies(
            overview=overview,
            online=online,
            member_structure=member_struct,
            member_assets=member_assets,
            thresholds=rule_cfg.thresholds,
            filter_summary=filter_summary,
        )
        return fact_bundle, anomalies, version_id, rule_hash, filter_hash, filter_summary

    def get_current_brief_or_scan(self, flt: DashboardFilter) -> dict[str, Any]:
        """返回当前版本+规则+筛选下的最新缓存简报；若尚未生成简报，则返回即时确定性异常扫描结果。"""
        fact_bundle, anomalies, version_id, rule_hash, filter_hash, filter_summary = self._compute_deterministic_inputs(
            flt
        )
        with Session(self.engine) as session:
            row = session.execute(
                select(AiReportORM)
                .where(
                    AiReportORM.version_id == version_id,
                    AiReportORM.rule_hash == rule_hash,
                    AiReportORM.filter_hash == filter_hash,
                )
                .order_by(AiReportORM.id.desc())
            ).scalars().first()
            if row is not None:
                return {
                    "has_report": True,
                    "cached": True,
                    "llm_status": self.get_llm_status(),
                    "report": self._orm_to_dict(row),
                }

        return {
            "has_report": False,
            "cached": False,
            "llm_status": self.get_llm_status(),
            "scan": {
                "version_id": version_id,
                "rule_hash": rule_hash,
                "filter_hash": filter_hash,
                "filter_summary": filter_summary,
                "fact_bundle": fact_bundle,
                "anomalies": anomalies,
            },
            "report": None,
        }

    def generate_brief(
        self,
        flt: DashboardFilter,
        *,
        force_refresh: bool = False,
        force_deterministic: bool = False,
        actor_username: str = "system",
        actor_role: str = "ANALYST",
        total_budget_sec: float = 120.0,
    ) -> dict[str, Any]:
        fact_bundle, anomalies, version_id, rule_hash, filter_hash, filter_summary = self._compute_deterministic_inputs(
            flt
        )

        if not force_refresh and not force_deterministic:
            llm_ready = self.llm_gateway.is_configured()
            with Session(self.engine) as session:
                candidates = session.execute(
                    select(AiReportORM)
                    .where(
                        AiReportORM.version_id == version_id,
                        AiReportORM.rule_hash == rule_hash,
                        AiReportORM.filter_hash == filter_hash,
                    )
                    .order_by(AiReportORM.id.desc())
                    .limit(10)
                ).scalars().all()
                for existing in candidates:
                    cached_dict = self._orm_to_dict(existing)
                    if llm_ready and cached_dict.get("generation_mode") != "llm":
                        continue
                    return {
                        "cached": True,
                        "llm_status": self.get_llm_status(),
                        "report": cached_dict,
                    }

        generation_mode = "deterministic"
        fallback_reason = ""
        model_name = "deterministic-rules-v1"
        prompt_tokens = 0
        completion_tokens = 0
        cost_rmb = Decimal("0.0000")
        structured_brief: AiBriefStructured | None = None
        messages: list[dict[str, str]] = []
        t_budget_start = time.monotonic()

        if force_deterministic:
            structured_brief = build_deterministic_brief(fact_bundle, anomalies)
            generation_mode = "deterministic"
        else:
            messages = _build_llm_messages(fact_bundle, anomalies)
            try:
                structured_brief, llm_resp = self.llm_gateway.chat_structured_with_repair(
                    messages,
                    AiBriefStructured,
                    temperature=0.15,
                    max_tokens=8192,
                    max_retries=2,
                    total_budget_sec=total_budget_sec,
                )
                generation_mode = "llm"
                model_name = llm_resp.model_name
                prompt_tokens = llm_resp.prompt_tokens
                completion_tokens = llm_resp.completion_tokens
                cost_rmb = llm_resp.cost_rmb
            except LLMNotConfiguredError:
                generation_mode = "deterministic_fallback"
                fallback_reason = "未配置大模型密钥，已自动切换为确定性规则引擎生成简报。"
                structured_brief = build_deterministic_brief(fact_bundle, anomalies)
            except InnerModelHostForbiddenError:
                generation_mode = "deterministic_fallback"
                fallback_reason = "启用了仅内网模型策略，外部模型端点已被安全拦截，已自动降级为确定性规则简报。"
                structured_brief = build_deterministic_brief(fact_bundle, anomalies)
            except (StructuredRepairError, LLMGatewayError) as exc:
                generation_mode = "deterministic_fallback"
                fallback_reason = f"大模型调用暂时不可用（{str(exc)[:220]}），已自动降级为确定性规则简报。"
                structured_brief = build_deterministic_brief(fact_bundle, anomalies)

        assert structured_brief is not None
        verification = verify_brief_facts(structured_brief, fact_bundle, anomalies)

        # R06.1 防幻觉闭环加固：LLM 首次核验未通过 -> 在总时间预算内定向回灌修正 1 次 -> 超时或复核仍不过则自动降级确定性规则简报
        if generation_mode == "llm" and not verification["passed"]:
            remaining_budget = total_budget_sec - (time.monotonic() - t_budget_start)
            if remaining_budget <= 5.0:
                generation_mode = "deterministic_fallback"
                model_name = "deterministic-rules-v1"
                fallback_reason = (
                    f"大模型输出核验未通过且已接近总时间预算上限（{total_budget_sec:.0f}s），"
                    "为避免网关超时已自动降级为确定性规则引擎生成，确保零编造数字。"
                )
                structured_brief = build_deterministic_brief(fact_bundle, anomalies)
                verification = {
                    **verify_brief_facts(structured_brief, fact_bundle, anomalies),
                    "fact_repair_applied": False,
                    "fallback_from_hallucination": True,
                }
            else:
                bad_ids = "、".join(verification["invalid_fact_ids"]) or "无"
                bad_nums = "、".join(verification["unverified_numbers"]) or "无"
                repair_messages = [
                    *messages,
                    {"role": "assistant", "content": structured_brief.model_dump_json()},
                    {
                        "role": "user",
                        "content": (
                            "你刚才生成的简报未通过确定性事实核验，具体未通过项如下：\n"
                            f"- 无效的 fact_id（不在 FactBundle 中）：{bad_ids}\n"
                            f"- 未在 FactBundle / 异常清单中匹配的带单位数值：{bad_nums}\n"
                            "请立即定向修正：删除或替换为 FactBundle 中真实存在的 fact_id 与精确数值，"
                            "严禁自行估算或编造任何数字，仅返回修正后的完整 JSON 对象。"
                        ),
                    },
                ]
                try:
                    repaired_brief, repair_resp = self.llm_gateway.chat_structured_with_repair(
                        repair_messages,
                        AiBriefStructured,
                        temperature=0.1,
                        max_tokens=8192,
                        max_retries=1,
                        total_budget_sec=remaining_budget,
                    )
                    prompt_tokens += repair_resp.prompt_tokens
                    completion_tokens += repair_resp.completion_tokens
                    cost_rmb = (cost_rmb + repair_resp.cost_rmb).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                    repaired_verif = verify_brief_facts(repaired_brief, fact_bundle, anomalies)
                    if repaired_verif["passed"]:
                        structured_brief = repaired_brief
                        verification = {**repaired_verif, "fact_repair_applied": True}
                    else:
                        still_ids = "、".join(repaired_verif["invalid_fact_ids"]) or "无"
                        still_nums = "、".join(repaired_verif["unverified_numbers"]) or "无"
                        generation_mode = "deterministic_fallback"
                        model_name = "deterministic-rules-v1"
                        fallback_reason = (
                            f"大模型输出经一次定向事实修正后仍含未核验项（无效锚点：{still_ids}；未匹配数值：{still_nums}），"
                            "已自动降级为确定性规则引擎生成，确保落盘与展示正文零编造数字。"
                        )
                        structured_brief = build_deterministic_brief(fact_bundle, anomalies)
                        verification = {
                            **verify_brief_facts(structured_brief, fact_bundle, anomalies),
                            "fact_repair_applied": True,
                            "fallback_from_hallucination": True,
                        }
                except (StructuredRepairError, LLMGatewayError) as exc:
                    generation_mode = "deterministic_fallback"
                    model_name = "deterministic-rules-v1"
                    fallback_reason = (
                        f"大模型事实修正调用失败（{str(exc)[:100]}），已自动降级为确定性规则引擎生成，确保零编造数字。"
                    )
                    structured_brief = build_deterministic_brief(fact_bundle, anomalies)
                    verification = {
                        **verify_brief_facts(structured_brief, fact_bundle, anomalies),
                        "fact_repair_applied": True,
                        "fallback_from_hallucination": True,
                    }
        now_str = format_cn_display(now_cn())
        summary_md = render_brief_markdown(
            brief=structured_brief,
            fact_bundle=fact_bundle,
            anomalies=anomalies,
            fact_verification=verification,
            generation_mode=generation_mode,
            model_name=model_name,
            created_at_cn=now_str,
        )

        stored_payload = {
            "fact_bundle": fact_bundle,
            "structured_brief": structured_brief.model_dump(mode="json"),
            "fact_verification": verification,
            "generation_mode": generation_mode,
            "fallback_reason": fallback_reason,
            "filter_summary": filter_summary,
        }

        with Session(self.engine) as session:
            row = AiReportORM(
                version_id=version_id,
                rule_hash=rule_hash,
                filter_hash=filter_hash,
                facts_json=json.dumps(stored_payload, ensure_ascii=False),
                anomalies_json=json.dumps(anomalies, ensure_ascii=False),
                summary_markdown=summary_md,
                model_name=model_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_rmb=cost_rmb,
                created_by=actor_username,
            )
            session.add(row)
            session.flush()
            session.add(
                AuditLogORM(
                    actor_username=actor_username,
                    actor_role=actor_role,
                    action="AI_BRIEF_GENERATED",
                    target_type="ai_report",
                    target_id=str(row.id),
                    detail_json=json.dumps(
                        {
                            "version_id": version_id,
                            "rule_hash": rule_hash,
                            "filter_hash": filter_hash,
                            "scope_label": filter_summary.get("scope_label", ""),
                            "generation_mode": generation_mode,
                            "model_name": model_name,
                            "prompt_tokens": prompt_tokens,
                            "completion_tokens": completion_tokens,
                            "fact_verification_passed": verification["passed"],
                        },
                        ensure_ascii=False,
                    ),
                    cost_rmb=cost_rmb,
                )
            )
            session.commit()
            session.refresh(row)
            return {
                "cached": False,
                "llm_status": self.get_llm_status(),
                "report": self._orm_to_dict(row),
            }

    def list_history(
        self,
        *,
        version_id: str | None = None,
        scope_supervisors: Sequence[str] = (),
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        scope_sorted = sorted(scope_supervisors)
        eff_limit = max(1, min(int(limit), 100))
        with Session(self.engine) as session:
            if not scope_sorted:
                stmt = select(AiReportORM).order_by(AiReportORM.id.desc())
                if version_id:
                    stmt = stmt.where(AiReportORM.version_id == version_id)
                rows = session.execute(stmt.limit(eff_limit)).scalars().all()
                return [self._orm_to_dict(row, include_full_facts=False) for row in rows]

            # 受限账号按游标分批扫描，避免因其他账号新简报较多导致先 LIMIT 截断丢失较早简报
            out: list[dict[str, Any]] = []
            cursor_id: int | None = None
            batch_size = max(eff_limit * 3, 100)
            while len(out) < eff_limit:
                stmt = select(AiReportORM).order_by(AiReportORM.id.desc())
                if version_id:
                    stmt = stmt.where(AiReportORM.version_id == version_id)
                if cursor_id is not None:
                    stmt = stmt.where(AiReportORM.id < cursor_id)
                rows = session.execute(stmt.limit(batch_size)).scalars().all()
                if not rows:
                    break
                cursor_id = rows[-1].id
                for row in rows:
                    parsed = self._orm_to_dict(row, include_full_facts=False)
                    rep_scope = sorted((parsed.get("filter_summary") or {}).get("scope_supervisors") or [])
                    if rep_scope != scope_sorted:
                        continue
                    out.append(parsed)
                    if len(out) >= eff_limit:
                        break
                if len(rows) < batch_size:
                    break
            return out

    def get_report(self, report_id: int, *, scope_supervisors: Sequence[str] = ()) -> dict[str, Any]:
        scope_sorted = sorted(scope_supervisors)
        with Session(self.engine) as session:
            row = session.execute(select(AiReportORM).where(AiReportORM.id == report_id)).scalar_one_or_none()
            if row is None:
                raise AiBriefNotFoundError(f"AI report not found: {report_id}")
            parsed = self._orm_to_dict(row)
            rep_scope = sorted((parsed.get("filter_summary") or {}).get("scope_supervisors") or [])
            if scope_sorted and rep_scope != scope_sorted:
                raise AiBriefNotFoundError(f"AI report not accessible in current supervisor scope: {report_id}")
            return parsed

    def export_report_markdown(
        self,
        report_id: int,
        *,
        scope_supervisors: Sequence[str] = (),
    ) -> tuple[str, bytes]:
        rep = self.get_report(report_id, scope_supervisors=scope_supervisors)
        meta = (rep.get("fact_bundle") or {}).get("meta") or {}
        month = _sanitize_filename_segment(str(meta.get("target_month") or "current").replace("/", "-"), "current")
        scope = _sanitize_filename_segment(str((rep.get("filter_summary") or {}).get("scope_label") or "区域"), "区域")
        filename = f"经营简报_{scope}_{month}_R{report_id}.md"
        cleaned_md = _strip_fact_ids_from_markdown_prose(str(rep.get("summary_markdown") or ""))
        return filename, cleaned_md.encode("utf-8")

    def _orm_to_dict(self, row: AiReportORM, *, include_full_facts: bool = True) -> dict[str, Any]:
        stored = json.loads(row.facts_json or "{}")
        anomalies = json.loads(row.anomalies_json or "[]")
        fact_bundle = stored.get("fact_bundle") or {}
        structured = stored.get("structured_brief") or {}
        verification = stored.get("fact_verification") or {}
        filter_summary = stored.get("filter_summary") or {}
        counts = fact_bundle.get("anomaly_counts") or {
            "red": sum(1 for a in anomalies if a.get("severity") == "red"),
            "amber": sum(1 for a in anomalies if a.get("severity") == "amber"),
            "green": sum(1 for a in anomalies if a.get("severity") == "green"),
            "total": len(anomalies),
        }
        result: dict[str, Any] = {
            "id": row.id,
            "version_id": row.version_id,
            "rule_hash": row.rule_hash,
            "filter_hash": row.filter_hash,
            "filter_summary": filter_summary,
            "generation_mode": stored.get("generation_mode") or "deterministic",
            "fallback_reason": stored.get("fallback_reason") or "",
            "model_name": row.model_name,
            "prompt_tokens": int(row.prompt_tokens or 0),
            "completion_tokens": int(row.completion_tokens or 0),
            "cost_rmb": str(row.cost_rmb) if row.cost_rmb is not None else "0.0000",
            "created_by": row.created_by,
            "created_at": format_cn_iso(row.created_at),
            "anomaly_counts": counts,
            "headline": structured.get("headline") or "",
            "fact_verification_passed": bool(verification.get("passed", True)),
        }
        if include_full_facts:
            result["structured_brief"] = structured
            result["fact_verification"] = verification
            result["fact_bundle"] = fact_bundle
            result["anomalies"] = anomalies
            result["summary_markdown"] = row.summary_markdown or ""
        return result
