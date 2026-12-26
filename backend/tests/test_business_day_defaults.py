"""D-0081：导入和校准按上海零点切日，保留源日期及显式历史截止日。"""
from datetime import date, datetime, timedelta, timezone

import openpyxl
import pandas as pd
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import business_time
from app.api import data_quality_calibration
from app.etl import mapping, pipeline
from app.etl.transform import transform
from app.models.inventory import Inventory


@pytest.fixture()
def shanghai_midnight(monkeypatch):
    midnight = datetime(2026, 6, 30, 16, tzinfo=timezone.utc)
    today = business_time.business_today(midnight)
    assert today == date(2026, 7, 1)
    monkeypatch.setattr(business_time, "business_today", lambda: today)
    return today


def test_new_inventory_snapshot_uses_shanghai_day(db, tmp_path, shanghai_midnight):
    path = tmp_path / "inventory.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["F0000001", "F0000002", "F0000003", "F0000004"])
    sheet.append(["产品库存ID", "产品名称(PN)", "库存数量", "仓库"])
    sheet.append(["INV-1", "PN-A", 1, "总仓"])
    workbook.save(path)

    batch = pipeline.run_import(db, str(path), path.name)
    assert db.scalar(select(Inventory.snapshot_date).where(
        Inventory.import_batch_id == batch.id
    )) == shanghai_midnight


def test_maintenance_future_date_only_flags_after_30_days(shanghai_midnight):
    rows = [{
        "数据ID(不可修改)": f"RID{days}",
        "需求单号": f"WBDD-{days}",
        "制单日期": (shanghai_midnight + timedelta(days=days)).isoformat(),
        "数据状态": "已生效",
        "需求明细.数据ID(不可修改)": f"LID{days}",
        "需求明细.需供货产品": "PN-A",
        "需求明细.需求数量": 1,
    } for days in (30, 31)]

    result = transform(pd.DataFrame(rows), mapping.MAINTENANCE)
    assert not result.errors
    assert [line["anomaly_flags"] for line in result.lines] == [[], ["future_date"]]
    assert result.orders["RID31"]["order_date"] == shanghai_midnight + timedelta(days=31)


def test_calibration_clamps_to_shanghai_day(monkeypatch, shanghai_midnight):
    monkeypatch.setattr(
        data_quality_calibration.svc, "purchase_price_preview", lambda db, **kwargs: kwargs,
    )

    def preview(**dates):
        return data_quality_calibration.purchase_price_preview(
            db=None, purchase_type=None, sample_limit=5, **dates,
        )

    yesterday = shanghai_midnight - timedelta(days=1)
    tomorrow = shanghai_midnight + timedelta(days=1)
    assert preview()["date_to"] == shanghai_midnight
    assert preview(date_to=tomorrow)["date_to"] == shanghai_midnight
    assert preview(date_to=yesterday)["date_to"] == yesterday
    with pytest.raises(HTTPException) as exc:
        preview(date_from=tomorrow)
    assert exc.value.status_code == 422
