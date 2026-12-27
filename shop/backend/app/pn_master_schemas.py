"""PN 主数据改名/别名接口的输入；拒绝未声明字段。"""

from pydantic import Field

from app.schema_base import StrictInput


class MasterRename(StrictInput):
    new_pn_std: str = Field(min_length=1, max_length=256)
    reason: str = Field(min_length=1, max_length=500)


class MasterAliasCreate(StrictInput):
    pn_raw: str = Field(min_length=1, max_length=256)
