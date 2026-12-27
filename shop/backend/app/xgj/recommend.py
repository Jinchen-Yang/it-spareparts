"""用实际同步的闲鱼类目和同 SKU 已完成订单预填，不根据档位推测商品描述。"""

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on

from app.xgj.order_models import StockOrder


def norm(text):
    return "".join(unicodedata.normalize("NFKC", text or "").upper().split())


# 只按完整平台名称落到可发布的 ID。专用配件放在宿主产品之前。
RULES = (
    ("硬盘盒|硬盘抽取盒|硬盘托架|硬盘架", ("硬盘盒", "其他存储设备")),
    ("电源线|数据线|转接线|连接线|线缆", ("连接线/转接线/延长线/数据线", "数码线材")),
    ("RAID|阵列卡|HBA|控制卡", ("阵列卡", "板卡配件")),
    ("散热器|散热片|风扇", ("电脑散热器", "散热器", "风扇")),
    ("显卡|GPU|图形加速卡", ("电脑显卡", "显卡", "板卡配件")),
    ("固态|SSD|NVME", ("电脑固态硬盘", "固态硬盘", "硬盘", "其他存储设备")),
    ("机械硬盘|HDD", ("机械硬盘", "硬盘", "其他存储设备")),
    ("硬盘|存储", ("硬盘", "其他存储设备")),
    ("内存|DIMM|DDR[2-6]", ("电脑内存", "内存")),
    ("处理器|CPU|XEON", ("CPU", "处理器")),
    ("主板", ("电脑主板", "主板")),
    ("网卡|以太网适配器", ("网卡", "板卡配件")),
    ("电源|PSU", ("电脑主机电源", "电源")),
    ("交换机", ("网络交换机", "交换机")),
    ("光模块|通信设备", ("光模块", "通信设备配件")),
    ("机箱", ("电脑机箱", "机箱")),
    ("服务器整机|^服务器$", ("电脑服务器", "服务器")),
)


def category_for(pn, choices):
    """按细分类、上一级分类和可发布的通用项依次回退。不生成平台 ID。"""
    for field in (pn.category_minor, pn.category_major):
        term = norm(field)
        if not term or term in {"其他", "其它", "未分类", "未知"}:
            continue
        if term in choices:
            return choices[term]
        for pattern, labels in RULES:
            if re.search(pattern, term):
                for label in labels:
                    if norm(label) in choices:
                        return choices[norm(label)]
                break
    for fallback in ("电脑配件", "电脑硬件及周边", "其他3C数码配件", "数码配件", "其他", "其它"):
        if norm(fallback) in choices:
            return choices[norm(fallback)]
    return None


def sold_prices(session, sku_ids):
    # 只读成功关联且履约完成的同档位单价。不能把运费、订单实付总额作单价。
    if not sku_ids:
        return {}
    rows = session.execute(
        select(StockOrder.sku_id, StockOrder.unit_price_cents)
        .where(
            StockOrder.sku_id.in_(sku_ids),
            StockOrder.order_status == 22,
            StockOrder.notice_status == 22,
            StockOrder.notice_refund == 0,
            StockOrder.sync_status == "done",
            StockOrder.refund_status == 0,
            StockOrder.refund_cents == 0,
            StockOrder.unit_price_cents.between(1, 100_000_000),
            StockOrder.paid_at > 0,
        )
        .ext(distinct_on(StockOrder.sku_id))
        .order_by(StockOrder.sku_id, StockOrder.paid_at.desc(), StockOrder.order_no.desc())
    )
    return {sku: price for sku, price in rows}


def catalog(session):
    from app.xianguanjia_models import XianguanjiaCategory as Category

    names = dict(
        session.execute(
            select(Category.channel_cat_id, Category.name).where(
                Category.category_id == 0, Category.active
            )
        ).all()
    )
    choices = {}
    for key, name in names.items():
        label = norm(name)
        choices[label] = None if label in choices else key
    return names, {name: key for name, key in choices.items() if key}
