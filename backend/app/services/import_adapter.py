"""Excel 列映射插槽：样例确认以前不能把未映射文件记入库存。"""

from typing import Protocol

from fastapi import Request

from app.inventory_schemas import NormalizedImportRow


class ImportNotConfigured(Exception):
    pass


class InvalidImportFile(Exception):
    """仅允许面向员工的错误，不包含原始 SN、来源或单元格值。"""


class ImportAdapter(Protocol):
    version: str
    configured: bool

    def parse(self, content: bytes, filename: str) -> list[NormalizedImportRow]: ...


class UnconfiguredImportAdapter:
    version = "unconfigured"
    configured = False

    def parse(self, content: bytes, filename: str) -> list[NormalizedImportRow]:
        raise ImportNotConfigured("等待业务方 Excel 样例确认列映射，当前不能入账")


def get_import_adapter(request: Request) -> ImportAdapter:
    return getattr(request.app.state, "import_adapter", UnconfiguredImportAdapter())
