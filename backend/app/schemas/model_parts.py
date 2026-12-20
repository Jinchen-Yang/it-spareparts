"""机型备件池的命令边界与预览基线。"""

import re
import unicodedata
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


def valid_id(value: str) -> str:
    if int(value) > 2**31 - 1:
        raise ValueError("编号超出范围")
    return value


# ECMAScript String.trim() 的 WhiteSpace 和 LineTerminator。U+FEFF 也会被员工复制进料号。
PN_EDGE_SPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def trim_raw_pn(value):
    return value.strip(PN_EDGE_SPACE) if isinstance(value, str) else value


Id = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,9}$"), AfterValidator(valid_id)]
RawPn = Annotated[str, StringConstraints(max_length=256), BeforeValidator(trim_raw_pn)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=192)]
Source = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2048)]
Position = Annotated[str, StringConstraints(strip_whitespace=True, max_length=512)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*")
    @classmethod
    def valid_postgres_text(cls, value):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str):
                if "\x00" in item:
                    raise ValueError("资料中不能包含空字符")
                try:
                    item.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError("文本包含无效的字符编码") from None
        return value


class Candidates(Payload):
    pns: list[RawPn] | None = Field(default=None, min_length=1, max_length=1000)
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)] | None = None

    @model_validator(mode="after")
    def one_search_mode(self):
        if (self.pns is None) == (self.q is None):
            raise ValueError("请选择精确核对清单或输入搜索词")
        return self


class Command(Payload):
    requestId: UUID
    expectedRevision: int = Field(strict=True, ge=0, le=2**31 - 1)


class Create(Command):
    action: Literal["create"]
    brand: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    name: Name
    aliases: list[Name] = Field(default_factory=list, max_length=60)


class ImportRow(Payload):
    line: int = Field(strict=True, gt=0, le=2**31 - 1)
    rawPn: RawPn
    position: Position = ""
    condition: Position = ""
    source: Source = ""
    reviewDecision: Annotated[str, StringConstraints(max_length=192)] | None = None
    ignore: bool = False
    partId: Id | None = None
    candidateIds: list[Id] = Field(max_length=1000)


class SkippedRow(Payload):
    line: int = Field(strict=True, gt=0, le=2**31 - 1)
    ignore: Literal[True]

    @model_validator(mode="before")
    @classmethod
    def discard_unusable_skipped_values(cls, value):
        # 完整、合法的旧载荷优先按 ImportRow 落审计并沿用其请求指纹。
        if (
            isinstance(value, dict)
            and value.get("ignore") is True
            and value.keys() <= ImportRow.model_fields.keys()
        ):
            return {k: value[k] for k in ("line", "ignore") if k in value}
        return value


CommandRow = Annotated[ImportRow | SkippedRow, Field(union_mode="left_to_right")]


class Import(Command):
    action: Literal["import"]
    modelId: Id
    rows: list[CommandRow] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def distinct_lines(self):
        if len({row.line for row in self.rows}) != len(self.rows):
            raise ValueError("清单原行号重复，请重新预览")
        return self


class Resolve(Command):
    action: Literal["resolve"]
    pendingId: Id
    partId: Id
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
    # 旧成功命令先按原指纹重放。新操作在写事务内要求明确的候选快照（可为空）。
    expectedCandidateIds: list[Id] | None = Field(default=None, max_length=1000)


class Remove(Command):
    action: Literal["remove"]
    modelId: Id
    partId: Id
    expectedMembershipVersion: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Rename(Command):
    action: Literal["rename"]
    modelId: Id
    name: Name


class Archive(Command):
    action: Literal["archive", "restore"]
    modelId: Id


class Merge(Command):
    action: Literal["merge"]
    modelId: Id
    targetModelId: Id


class SelectedMember(Payload):
    partId: Id
    expectedMembershipVersion: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class SelectedCommand(Command):
    modelId: Id
    items: list[SelectedMember] = Field(min_length=1, max_length=1000)

    @field_validator("items")
    @classmethod
    def distinct_items(cls, values):
        if len({item.partId for item in values}) != len(values):
            raise ValueError("已选清单中有重复备件")
        return values


class Group(SelectedCommand):
    action: Literal["group"]
    groupName: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None

    @field_validator("groupName", mode="before")
    @classmethod
    def single_line(cls, value):
        if isinstance(value, str):
            if re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]", value):
                raise ValueError("组名不能包含换行、控制字符或 Excel 不支持的字符")
            if not any(unicodedata.category(ch)[0] in "LNPS" for ch in value):
                raise ValueError("组名需包含可见字符")
            return value.strip(PN_EDGE_SPACE)
        return value


class Transfer(SelectedCommand):
    action: Literal["transfer"]
    mode: Literal["add", "move", "remove"]
    targetModelId: Id | None = None

    @model_validator(mode="after")
    def destination(self):
        if (self.mode == "remove") != (self.targetModelId is None):
            raise ValueError("加入或移动需要目标池，移出只选择来源池")
        return self


class Clone(SelectedCommand):
    action: Literal["copy", "split"]
    brand: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    name: Name
    keepSource: bool = False


class EditedEvidence(Payload):
    # Legacy evidence can exceed current import limits; read-only identity fields are checked against storage.
    rawPns: list[str]
    position: Position
    condition: Position
    source: str
    status: Literal["confirmed", "needs_review"]


class Annotate(Command, SelectedMember):
    action: Literal["annotate"]
    modelId: Id
    quantity: int | None = Field(ge=1, le=2147483647, strict=True)
    note: Source = ""
    evidence: list[EditedEvidence] | None = Field(default=None, min_length=1, max_length=1000)


CommandBody = Annotated[
    Create | Import | Resolve | Remove | Rename | Archive | Merge | Transfer | Clone | Annotate | Group,
    Field(discriminator="action"),
]
