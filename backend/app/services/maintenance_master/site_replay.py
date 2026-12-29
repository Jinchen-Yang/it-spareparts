"""自动编号和旧版手工录入的领用事实重放校验。"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.models.maintenance_project_operations import (
    MaintenanceSiteIssue,
    MaintenanceSiteIssueLine,
)
from app.services.maintenance_expense_collection_workbook import WorkbookError
from app.services.maintenance_master.layout import (
    V2_SITE_BASE_FIELDS,
    _SITE_REPLAY_DETAIL_LIMIT,
    _SITE_REPLAY_FIX_HINT,
)
from app.services.maintenance_master.site_intents import _SiteAddressPatch
from app.services.maintenance_master.site_rows import _v2_site_identity_values
from app.services.maintenance_workbook_v2_values import _v2_hash_value, _v2_row_base_hash


@dataclass
class SiteReplayConflicts:
    total: int = 0
    rows: list[dict] = field(default_factory=list)

    def conflicts_with(
        self, existing_line: MaintenanceSiteIssueLine, existing_issue: MaintenanceSiteIssue,
        replay_values: dict, *, row_no: int, generated: bool, demand_no: str | None,
        address_patch: _SiteAddressPatch,
    ) -> bool:
        pn, serial_number = replay_values["PN"], replay_values["SN"] or None
        stored_values = _v2_site_identity_values(existing_line, existing_issue)
        if (_v2_row_base_hash(replay_values, V2_SITE_BASE_FIELDS)
                != _v2_row_base_hash(stored_values, V2_SITE_BASE_FIELDS)
                or (generated and existing_line.demand_order_no != demand_no)
                or (address_patch.action != "keep" and (address_patch.value or "") != (existing_issue.site_location or ""))):
            self.total += 1
            if len(self.rows) < _SITE_REPLAY_DETAIL_LIMIT:
                # Use exactly the existing comparison normalization, including
                # ISO dates and Decimal strings; never expose whole ORM rows.
                differences = [
                    {"field": name, "old": _v2_hash_value(stored_values.get(name)),
                     "new": _v2_hash_value(replay_values.get(name))}
                    for name in V2_SITE_BASE_FIELDS
                    if _v2_hash_value(stored_values.get(name)) != _v2_hash_value(replay_values.get(name))
                ]
                if generated and existing_line.demand_order_no != demand_no:
                    differences.append({"field": "关联需求单号",
                                        "old": _v2_hash_value(existing_line.demand_order_no),
                                        "new": _v2_hash_value(demand_no)})
                if (address_patch.action != "keep"
                        and (address_patch.value or "") != (existing_issue.site_location or "")):
                    differences.append({"field": "领用地址",
                                        "old": existing_issue.site_location or "",
                                        "new": address_patch.value or ""})
                self.rows.append({
                    "row_no": row_no, "entity_id": existing_line.issue_line_id,
                    "issue_no": existing_issue.display_no_effective,
                    "pn": pn, "sn": serial_number or "", "differences": differences,
                })
            return True
        return False

    def raise_if_conflicts(self) -> None:
        if self.total:
            first = self.rows[0]
            changed_fields = "、".join(item["field"] for item in first["differences"])
            raise WorkbookError(
                "stale_site_replay",
                f"共 {self.total} 行与已入库领用记录冲突，首行：第 {first['row_no']} 行"
                f"（领用单号 {first['issue_no']}，PN {first['pn']}，SN {first['sn'] or '空'}）"
                f"的{changed_fields}不同。{_SITE_REPLAY_FIX_HINT}",
                details={"rows": self.rows, "total_count": self.total,
                         "fix_hint": _SITE_REPLAY_FIX_HINT},
            )
