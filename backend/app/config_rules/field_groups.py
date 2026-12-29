"""按数据权限递归遮罩的响应字段。角色与权限模板由 app.permissions 维护。"""

# 字段组：权限按"组"控制，不按单字段，避免漏字段被反推
FIELD_GROUPS = {
    "supplier_info": [
        "supplier_id",
        "supplier_name",
        "supplier_code",
        "supplier_type",
        "supplier_contact",
        "supplier_phone",
        "supplier",
        # §8.8 采购来源渠道也属"从谁/从哪类进货"情报，随 data_supplier 一并遮
        "source_channel",
        "source_key",
        "channel",
    ],
    "customer_info": [
        "customer_id",
        "customer_name",
        "customer_city",
        "customer_contact",
        "customer_phone",
        "customer",
        "end_customer",
        # 客户类型 / 来源（DimCustomer 维度列，D-44 销售看板单头与分组用）：
        # 属客户画像情报，缺 data_customer 时随组遮；仅 ETL 内部同名 dict 键不受影响。
        "customer_type",
        "customer_source",
    ],
    # 注：unit_price 在采购行=成本、销售行=售价(营收)同名 → sales 关 data_purchase_cost 时
    # 逐行 unit_price 一并遮掉（个别成交价对销售也不外露）。销售要的是「聚合成交参考价」，
    # 由 avg_sale_price / avg_sale_price_90d / ref_sale_price 提供（不在本组，sales 可见）。
    # ⚠️ 脱敏靠精确 key 匹配：服务层产出的派生键名必须逐字登记，差一字即漏（见下面成组补登）。
    "purchase_cost": [
        "unit_price",
        "avg_cost",
        "latest_cost",
        "matched_cost",
        "weighted_avg_cost",
        "cost_moving_avg",
        "cost_fifo",
        "cost_moving_avg_ex",
        "cost_moving_avg_inc",
        "cost_fifo_ex",
        "cost_fifo_inc",
        "revenue_costed_ex",
        "revenue_costed_inc",
        "line_amount",
        "inventory_value",
        "unit_cost",
        "recent_purchase_price",
        "cost",
        "cost_amount",
        # part_overview._profit_summary 的聚合成本派生键
        "avg_purchase_cost",
        "avg_cost_moving",
        "avg_cost_fifo",
        # part_overview.quick_pricing 的近期采购价窗口键（AI 批量查价/整机拆解）
        "last_purchase_price",
        "recent_purchase_avg",
        "recent_purchase_min",
        "recent_purchase_max",
        # §8.8 采购分析面板派生价格/金额键（任何新派生键必须登记，否则对无
        # data_purchase_cost 角色静默泄漏成本——见 2026-06-15 销售越权教训）
        "total_amount",
        # 采购分析（D-39，Round1）三口径派生键：实付、名义占比（inc/ex 两侧）、
        # 名义侧标记、分类拆行后按单头税率规则换算的行级含税/不含税额——漏登记即
        # 绕过 data_purchase_cost 泄漏采购额（断言测试见 test_purchase_analytics_api.py）。
        "amount_paid",
        "tail_payments",
        "purchase_paid_tail_amount",
        "purchase_pending_tail_amount",
        "nominal_inc_share",
        "nominal_ex_share",
        "nominal_side",
        "line_amount_inc",
        "line_amount_ex",
        "total_amount_inc",
        "total_amount_ex",
        "amount",
        "amount_inc",
        "amount_ex",
        # 销售分析 KPI 合计键（D-41）：summary 的 amount_*_total 与订单行的
        # amount_ex_tax/amount_inc_tax 同口径同组——合计值也是采购/销售金额，
        # 漏登记会绕过 data_purchase_cost 泄漏（#397 (4)）。
        "amount_inc_tax_total",
        "amount_ex_tax_total",
        # 金额区间拖动条上限（D-44 §7 / Q-A-03 修订）：三口径 max 全走成本权限——
        # 营收口径的上限同样泄漏金额分布，无 data_purchase_cost 一并置 null
        # （api/sales_analytics.filter_options 的 amounts_visible 是第一道，此处
        # 登记是通用 apply_field_visibility 的双保险）。
        # 注：revenue_costed / cost_coverage 不登记——老板看板 /dashboard/sales 同名
        # 键对 boss 公开，全局登记会连带改变看板与 /api/profit 的既有契约；销售分析
        # 模块在 data_profit 不可见时做结构化置 null（先例：/api/profit 的
        # revenue_costed 模块级收敛，见 api/sales_analytics.py 模块 docstring）。
        "amount_ex_tax_max",
        "amount_inc_tax_max",
        "revenue_max",
        "price_ex",
        "price_inc",
        "price_ex_min",
        "price_ex_max",
        "price_ex_last",
        "price_ex_avg",
        "price_inc_min",
        "price_inc_max",
        "price_inc_last",
        "price_inc_avg",
        "price_last",
        # 维保项目成本派生键（maintenance_cost 聚合 cost_total/inc/ex + 明细行
        # unit_cost/cost_amount 已在上；成本来源/取价元信息同样可反推成本口径，一并登记）
        "cost_total",
        "cost_inc",
        "cost_ex",
        "actual_cost_inc",
        "actual_cost_ex",
        "estimated_cost_inc",
        "estimated_cost_ex",
        "known_cost_total",
        "actual_lines",
        "estimated_lines",
        "missing_cost_lines",
        "cost_quality",
        "cost_tier",
        "by_source",
        "coverage_pct",
        "cost_source",
        "cost_tax_basis",
        "price_month",
        "trace_months",
        "linked_purchase_order_no",
        # 维保双税成本底座与历史补价 provenance（均可反推采购/销售成本事实）
        "unit_cost_inc_tax",
        "unit_cost_ex_tax",
        "cost_amount_inc_tax",
        "cost_amount_ex_tax",
        "parts_cost_inc_tax",
        "parts_cost_ex_tax",
        "parts_cost_inc_tax_complete",
        "parts_cost_ex_tax_complete",
        "parts_cost_inc_tax_quality",
        "parts_cost_ex_tax_quality",
        "parts_cost_inc_tax_missing_lines",
        "parts_cost_ex_tax_missing_lines",
        "reference_side",
        "reference_pool_group_id",
        "reference_pool_version",
        "reference_sample_count",
        "reference_from_date",
        "reference_to_date",
        "reference_latest_date",
        # 稳定项目成本证据与销售回退估算（#203）。这些派生金额、行数、
        # 估算标记和展示口径均会暴露成本事实；逐字登记，保证未来任一响应
        # 复用时也由 apply_field_visibility 统一失败关闭。
        "site_requisition_priced_cost_ex_tax",
        "site_requisition_priced_cost_inc_tax",
        "sales_estimate_cost_ex_tax",
        "sales_estimate_cost_inc_tax",
        "sales_estimate_lines",
        "sales_estimate_count",
        "cost_progress_includes_sales_estimate",
        "cost_progress_label",
        "cost_evidence_kind",
        "cost_is_estimate",
        "cost_source_label",
        # 老板看板（dashboard/pool）派生成本键：采购额、采购价统计容器、
        # 未税单价、池标杆成本、双端溢价、两级节省——全部反推采购成本，随 data_purchase_cost 遮。
        # 容器级登记（purchase_price/benchmark/savings）避免与销售侧同名内层键(wavg/median)冲突。
        "purchase_ex_tax",
        "purchase_inc_tax",
        "purchase_price",
        "unit_price_ex_tax",
        "unit_price_inc_tax",
        "amount_ex_tax",
        "amount_inc_tax",
        "benchmark",
        "savings",
        "theoretical_saving",
        "supply_available_upper",
        "theoretical_max",
        "unit_saving",
        "cost_ex_tax",
        "purchase_premium_pct",
        # 订单拉通-采购侧一单一行的未税采购额（键名带 total_ 前缀，与上面容器键
        # purchase_ex_tax 不同名，复审 P0：漏登记会绕过 data_purchase_cost 泄漏采购额）
        "total_ex_tax",
        "total_inc_tax",
        # 池成员"采购溢价判定"布尔：反推该型号采购价高于标杆（采购成本比较信号）
        "brand_premium_purchase",
        # 维保 v2（§16）：盈亏看板与取价元信息派生键（budget=合同额亦可反推毛利）
        "spent",
        "spent_parts",
        "spent_expense",
        "budget",
        "remaining",
        "remaining_pct",
        "low_conf_pct",
        "price_distance_days",
        "confidence",
        # 看板 v2（订单嵌套 parts / 池窗口指标）：池采购均价、采购指标容器
        # （内含与销售侧同名的 total_amount/weighted_avg_unit_price 等，容器级遮，
        # 沿用 purchase_price 容器先例）。pool_avg_delta* 两侧同名——销售侧行价
        # 被本组遮（unit_price 同名先例）而池销售均价公开，差额不遮即可
        # "均价+差额"反推行价，故差额随本组一起遮。
        "pool_avg_purchase_price",
        "purchase_metrics",
        "pool_avg_delta",
        "pool_avg_delta_pct",
        # 数据治理汇总里的成本可追溯派生信号；数值虽非金额，仍会暴露
        # 成本是否匹配/估算，随采购成本权限一起隐藏。
        "sales_no_cost",
        "sales_fallback_cost",
        "traceable_pct",
        # 与人工约束价的差额：价-差=约束价、价-差=行价，两头都能反推 →
        # 双登记（本组 + pool_price_governance），任一组关闭即遮
        "manual_limit_delta",
        "manual_limit_delta_pct",
    ],
    # 毛利金额：能反推成本（profit.aggregate 两法派生键一并登记）
    # total_gross_profit = 订单拉通-销售侧一单一行毛利（键名带 total_ 前缀，与 gross_profit
    # 不同名，复审 P0：漏登记会绕过 data_profit 泄漏毛利）
    "profit_amount": [
        "gross_profit",
        "gross_profit_ex",
        "gross_profit_inc",
        "gross_profit_moving",
        "gross_profit_moving_ex",
        "gross_profit_moving_inc",
        "gross_profit_fifo",
        "gross_profit_fifo_ex",
        "gross_profit_fifo_inc",
        "total_gross_profit",
        "total_gross_profit_ex",
        "total_gross_profit_inc",
        # 维保合同毛利、费用门禁和状态；状态本身也会泄漏盈亏/证据结论，
        # 必须随 data_profit 一起递归遮蔽。不要登记通用 revenue_inc/ex：
        # 普通销售营收使用同名键且本来公开；维保服务在受限分支结构化清空收入。
        "parts_gross_profit_inc",
        "parts_gross_profit_ex",
        "parts_profit_status_inc",
        "parts_profit_status_ex",
        "expense_inc",
        "expense_ex",
        # 费用快照完整性与证据状态本身会泄漏逐合同财务数据覆盖情况。
        "expense_data_available",
        "expense_evidence_status",
        "contribution_profit_inc",
        "contribution_profit_ex",
        "contribution_status_inc",
        "contribution_status_ex",
        # 维保预算消耗参考决策；禁止登记通用 status（会误伤流程状态）
        "decision_status",
        "contract_amount",
        "contract_amount_inc_tax",
        "total_contract_amount",
        "budget",
        "remaining",
        "remaining_pct",
    ],
    # 毛利率：见反推警告（_profit_summary 与 profit.aggregate 的两法派生键一并登记）
    "profit_rate": [
        "gross_margin",
        "avg_margin",
        "margin_band",
        "avg_margin_moving",
        "avg_margin_fifo",
        "gross_margin_moving",
        "gross_margin_fifo",
        "parts_gross_margin_inc",
        "parts_gross_margin_ex",
        "contribution_margin_inc",
        "contribution_margin_ex",
        # 数据治理汇总/指标里的盈亏派生结论同样属于利润信息。
        "sales_neg_margin",
        "margin_computable_pct",
    ],
    # 互通池价格治理（data_pool_price_governance，§12）：人工约束价及其原始录入值。
    # 关掉后管理页/池详情的约束价全为 null；Slice 2 起的越线差额/越线标记派生键
    # （delta_amount/delta_pct/relation_to_constraint/violation_count 等）产出时必须补登记到本组。
    "pool_price_governance": [
        "purchase_ceiling_ex_tax",
        "sales_floor_ex_tax",
        "purchase_input_value",
        "sales_input_value",
        # 看板 v2：约束价的契约名（池列表/详情/订单行参考）与越线计数。
        # 越线计数随治理权限遮（防靠排序/颜色反推金额）；服务层另有
        # 结构性降级——reference_status 对治理关闭者只给池均价口径
        # （多行"可见价格×越线布尔"可二分逼出约束价原值）。
        "max_purchase_price",
        "min_sale_price",
        "purchase_violation_count",
        "sale_violation_count",
        # DEV-06 早会纪律摘要：实际价、约束价、逐件/合计差额与
        # 聚合次数/金额。API 另做结构性失败关闭，避免靠空值位置、
        # 人员排序或记录条数反推约束；字段组是第二道纵深防线。
        "actual_unit_ex_tax",
        "manual_limit_ex_tax",
        "unit_gap",
        "total_gap",
        "purchase_total_gap",
        "sales_total_gap",
        "violation_line_count",
        # DEV-09A price-map：用独有容器名做第二道递归脱敏，避免把
        # stats/value/relation 等全局通用键登记后误伤其它接口。
        # delta/price_ex_tax 同时登记，防未来调用方拆平容器时漏遮。
        "current_reference",
        "latest_raw_record",
        "quality_counts",
        "delta_amount",
        "delta_pct",
        "price_ex_tax",
        # 与约束价的差额（双登记，另见 purchase_cost 组注）
        "manual_limit_delta",
        "manual_limit_delta_pct",
    ],
    # 销售单对账快照（D-40 §6，data_reconciliation）：已对账/待对账/退货已对账、
    # 快照订单金额、数据截至与含退货展示值。全部用 reconciled_/pending_ 前缀的
    # 全局唯一键名——绝不能登记 as_of、order_amount 这类通用键，否则会把其他
    # 接口的同名字段一并误遮。新增派生键（如未来 KPI 对账合计）必须同步登记，
    # 并由 tests/test_sales_analytics_api.py::test_reconciliation_keys_registered 守望。
    "sales_reconciliation": [
        "reconciled_amount",
        "pending_amount",
        "return_reconciled_amount",
        "order_amount_at_snapshot",
        "reconciled_as_of",
        "reconciled_display",
        "sales_receivable_amount",
        "sales_receivable_total",
        "sales_receivable_missing",
    ],
}

# 字段级脱敏的唯一真值源是 app/permissions.py 的 ROLE_TEMPLATES（按 data_* 开关）。
# 旧的 ROLE_FIELD_VISIBILITY 表已于 2026-06-15 删除——它是 security._hidden_fields 的旧
# token 回退表，与 permissions 模板口径相反，导致"同一角色因 token 新旧而脱敏结果相反"。
# 现回退也走 permissions.template_for(role)，单一真值源。要改"某角色看不看成本/毛利"，
# 改 permissions.ROLE_TEMPLATES 即可；逐单销售成交明细的隐藏另在 security.anonymize_sales_rows。
