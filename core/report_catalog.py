# -*- coding: utf-8 -*-
"""R01 / R10.5 · 上游 WebOperon 标准报表目录契约（24 份核心必选表 + 可选扩展表）。"""
from __future__ import annotations

from dataclasses import dataclass

EXPECTED_REPORT_COUNT: int = 24


@dataclass(frozen=True)
class ReportCatalogItem:
    report_key: str
    name: str
    system: str  # bi_finereport | bi_finebi | pos | ec
    period: str  # current | prior
    area_policy: str  # region | all
    file_ext: str = ".xlsx"
    contains_pii: bool = False
    optional: bool = False
    summary_row_markers: tuple[str, ...] = ("合计", "总计", "整体 - 汇总")
    description: str = ""


REPORT_CATALOG: tuple[ReportCatalogItem, ...] = (
    # --- BI FineReport (11) ---
    ReportCatalogItem(
        report_key="bi_4204_current",
        name="4204-新老顾客消费行为分析-门店",
        system="bi_finereport",
        period="current",
        area_policy="region",
        description="门店当/同期销售、净单数、件数、客单价、客单件、大单、一单四+占比、新老顾客业绩",
    ),
    ReportCatalogItem(
        report_key="bi_4203_current",
        name="4203-新老顾客消费行为分析-区域",
        system="bi_finereport",
        period="current",
        area_policy="all",
        description="全区域销售与新老客行为汇总（东北区域总计四方勾稽锚点之一）",
    ),
    ReportCatalogItem(
        report_key="bi_4302_current",
        name="4302-每日会员回购统计-主维护门店-当期",
        system="bi_finereport",
        period="current",
        area_policy="all",
        description="主维护门店当期金卡+/有效休眠生日/6A/6B/6C/无效(400天以上)期初人数与回购数据",
    ),
    ReportCatalogItem(
        report_key="bi_4302_prior",
        name="4302-每日会员回购统计-主维护门店-同期",
        system="bi_finereport",
        period="prior",
        area_policy="all",
        description="主维护门店同期 6 类会员分组期初人数与回购数据",
    ),
    ReportCatalogItem(
        report_key="bi_4112_current",
        name="4112-加企微及绑定商城-主维护店铺-当期",
        system="bi_finereport",
        period="current",
        area_policy="all",
        description="门店导购参与率、老/新会员消费及加企微绑商城汇总",
    ),
    ReportCatalogItem(
        report_key="bi_4112_prior",
        name="4112-加企微及绑定商城-主维护店铺-同期",
        system="bi_finereport",
        period="prior",
        area_policy="all",
        description="同期门店导购参与率、老/新会员消费及加企微绑商城汇总",
    ),
    ReportCatalogItem(
        report_key="bi_4113_current",
        name="4113-加企微及绑定商城-会员明细",
        system="bi_finereport",
        period="current",
        area_policy="region",
        contains_pii=True,
        description="当期全量消费会员品牌卡明细（按卡级消费人数与贡献金额；含 PII 须脱敏）",
    ),
    ReportCatalogItem(
        report_key="bi_4113_prior",
        name="4113-加企微及绑定商城-会员明细-同期",
        system="bi_finereport",
        period="prior",
        area_policy="region",
        contains_pii=True,
        description="同期全量消费会员品牌卡明细（补齐第 3 页卡级贡献同比；含 PII 须脱敏）",
    ),
    ReportCatalogItem(
        report_key="bi_4411_current",
        name="4411-券使用-核销门店及券类别",
        system="bi_finereport",
        period="current",
        area_policy="region",
        description="门店×券类别当/同期核销数量、用券金额与带动销售额",
    ),
    ReportCatalogItem(
        report_key="bi_4406_current",
        name="4406-礼品核销-门店",
        system="bi_finereport",
        period="current",
        area_policy="region",
        description="门店礼品期初/期末库存、核销量、带动销售额、有礼品订单数与门店总销售额（含整体-汇总末行）",
    ),
    ReportCatalogItem(
        report_key="bi_4407_current",
        name="4407-礼品核销-明细",
        system="bi_finereport",
        period="current",
        area_policy="region",
        contains_pii=True,
        description="会员级礼品核销与购买转化明细（含卡级与 PII 须脱敏，含整体-汇总末行）",
    ),
    # --- BI FineBI (9) ---
    ReportCatalogItem(
        report_key="bi_4105_current",
        name="4105-新开发及消费-主维护店铺-当期",
        system="bi_finebi",
        period="current",
        area_policy="region",
        description="主维护门店当期新注册/新会员、累计与期间企微添加、品牌会员消费金额",
    ),
    ReportCatalogItem(
        report_key="bi_4105_prior",
        name="4105-新开发及消费-主维护店铺-同期",
        system="bi_finebi",
        period="prior",
        area_policy="region",
        description="主维护门店同期新开发与品牌会员消费金额",
    ),
    ReportCatalogItem(
        report_key="bi_4404_current",
        name="4404-充值数据仪表板",
        system="bi_finebi",
        period="current",
        area_policy="region",
        contains_pii=True,
        description="多 Sheet：阶段充值（区域/督导/战队/店铺/明细）、储值余额汇总与明细、阶段 CS 卡消费（含 PII 须脱敏）",
    ),
    ReportCatalogItem(
        report_key="bi_2101_area_current",
        name="2101-销售计划达成-区域",
        system="bi_finebi",
        period="current",
        area_policy="all",
        description="全国各区域销售目标、当期达成、同期与完成率",
    ),
    ReportCatalogItem(
        report_key="bi_2101_store_current",
        name="2101-销售计划达成-店铺明细",
        system="bi_finebi",
        period="current",
        area_policy="region",
        description="门店权威主数据（运营负责人/战队/业态/店铺编码/合柜类型）与当/同期销售计划达成",
    ),
    ReportCatalogItem(
        report_key="bi_2106_current",
        name="2106-商品及会员自由查询",
        system="bi_finebi",
        period="current",
        area_policy="region",
        contains_pii=True,
        description="当期全品牌全渠道逐日订单明细（POS + EEKA商城 + 品牌官方商城；含 PII 须脱敏）",
    ),
    ReportCatalogItem(
        report_key="bi_2106_prior",
        name="2106-商品及会员自由查询-同期",
        system="bi_finebi",
        period="prior",
        area_policy="region",
        contains_pii=True,
        description="同期全品牌全渠道逐日订单明细（支撑第 1 页日趋势同期线与第 2 页商城同比；含 PII 须脱敏）",
    ),
    ReportCatalogItem(
        report_key="bi_4104_current",
        name="4104-会员资产-会员人数-消费品牌",
        system="bi_finebi",
        period="current",
        area_policy="region",
        description="全量存量会员资产多 Sheet（主维护区域卡级/时长人数与本月生日人数，须剥离合计行）",
    ),
    ReportCatalogItem(
        report_key="bi_4115_current",
        name="4115-区域积分消化",
        system="bi_finebi",
        period="current",
        area_policy="region",
        description="主维护门店积分新增与积分消化（兼容东北单区域与全国多区域格式）",
    ),
    # --- POS (1) ---
    ReportCatalogItem(
        report_key="pos_recharge_current",
        name="POS-充值消费记录查询",
        system="pos",
        period="current",
        area_policy="region",
        file_ext=".xls",
        contains_pii=True,
        description="门店储值本金账户消费记录（提货消费金额权威源；含 PII 须脱敏）",
    ),
    # --- EC (3) ---
    ReportCatalogItem(
        report_key="ec_moment_current",
        name="EC-朋友圈执行明细",
        system="ec",
        period="current",
        area_policy="all",
        description="企微朋友圈发送明细（按大区 QY1201 过滤，剔除无需发送/创建失败）",
    ),
    ReportCatalogItem(
        report_key="ec_chat_current",
        name="EC-群发执行明细",
        system="ec",
        period="current",
        area_policy="all",
        description="企微群发执行明细（按大区 QY1201 过滤，剔除无需发送/创建失败）",
    ),
    ReportCatalogItem(
        report_key="ec_task_store_current",
        name="EC-邀约任务完成_店铺",
        system="ec",
        period="current",
        area_policy="all",
        description="门店 13 类邀约任务维护与回购明细（默认核心 6 类：金卡+/黑金卡常规及降级 + 即将升级准黑金卡 + 有效休眠生日）",
    ),
    # --- 可选扩展表（不改变 24 张核心必选表基线，向后兼容历史 24 表快照） ---
    ReportCatalogItem(
        report_key="bi_4409_current",
        name="4409-券使用-开发门店及券类别",
        system="bi_finereport",
        period="current",
        area_policy="region",
        contains_pii=False,
        optional=True,
        description="开发门店×券类别当/同期发券数量、发券金额、核销数量(当前)、用券金额(当前)与带动销售额（可选扩展表）",
    ),
)

CORE_REPORT_CATALOG: tuple[ReportCatalogItem, ...] = tuple(item for item in REPORT_CATALOG if not item.optional)
CORE_REPORT_KEYS: frozenset[str] = frozenset(item.report_key for item in CORE_REPORT_CATALOG)
OPTIONAL_REPORT_KEYS: frozenset[str] = frozenset(item.report_key for item in REPORT_CATALOG if item.optional)

assert len(CORE_REPORT_CATALOG) == EXPECTED_REPORT_COUNT

REPORT_CATALOG_MAP: dict[str, ReportCatalogItem] = {item.report_key: item for item in REPORT_CATALOG}


def get_report_spec(report_key: str) -> ReportCatalogItem:
    try:
        return REPORT_CATALOG_MAP[report_key]
    except KeyError as exc:
        raise KeyError(f"Unknown report_key: {report_key!r}") from exc
