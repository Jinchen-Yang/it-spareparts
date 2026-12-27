"""只读取经批准的旧 PN、PN 图片和数量账表，不读取单件档案。"""

import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.services.image_processing import ImageInfo, inspect_image
from app.services.pn import normalize_pn


class MigrationError(ValueError):
    pass


@dataclass(frozen=True)
class SourceImage:
    source_id: str
    pn_norm: str
    object_key: str
    filename: str
    mime_type: str
    sha256: str
    size: int
    provider: str
    kind: str
    position: int


@dataclass(frozen=True)
class SourceAccount:
    source_id: str
    pn_norm: str
    head: str
    quantity: int
    description: str


@dataclass(frozen=True)
class SourcePN:
    pn_norm: str
    pn_display: str
    brand: str = ""
    category_major: str = ""
    category_minor: str = ""
    description: str = ""


@dataclass(frozen=True)
class Snapshot:
    pns: tuple[SourcePN, ...]
    images: tuple[SourceImage, ...]
    accounts: tuple[SourceAccount, ...]

    @property
    def fingerprint(self) -> str:
        return digest(asdict(self))


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def normalize(value: str) -> str:
    normalized = normalize_pn(value)
    if not normalized or len(normalized) > 256:
        raise MigrationError("旧 PN 为空或超长，先修订映射后再迁移")
    return normalized


def read_snapshot(engine: Engine) -> Snapshot:
    """整个读取使用一致的只读快照；数据库账号还应仅有下列五表的 SELECT 权限。"""
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout = '60s'"))
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            if revision != "0009_part_accounts":
                raise MigrationError("旧库必须是已核对的 0009_part_accounts；其他版本需先审核结构")
            catalog = (
                connection.execute(
                    text(
                        "SELECT pn_norm, pn_display, brand, category_major, "
                        "category_minor, description "
                        "FROM catalog_part ORDER BY pn_norm"
                    )
                )
                .mappings()
                .all()
            )
            metadata = (
                connection.execute(
                    text("SELECT pn_norm, description FROM merch_part_media_meta ORDER BY pn_norm")
                )
                .mappings()
                .all()
            )
            media = (
                connection.execute(
                    text(
                        "SELECT m.media_id, m.pn_norm, m.kind, m.position, f.object_key, "
                        "f.original_name, f.mime_type, f.sha256, f.size_bytes, f.storage_provider "
                        "FROM merch_part_media m JOIN platform_stored_file f "
                        "ON f.file_id=m.file_id "
                        "WHERE m.removed_at IS NULL "
                        "ORDER BY m.pn_norm, CASE WHEN m.kind='photo_main' THEN 0 ELSE 1 END, "
                        "m.position, m.uploaded_at, m.media_id"
                    )
                )
                .mappings()
                .all()
            )
            accounts = (
                connection.execute(
                    text(
                        "SELECT account_id, head, pn_norm, condition, description, "
                        "file_quantity + manual_delta AS quantity "
                        "FROM dossier_part_account ORDER BY pn_norm, account_id"
                    )
                )
                .mappings()
                .all()
            )
    return build_snapshot(catalog, metadata, media, accounts)


def build_snapshot(catalog, metadata, media, accounts) -> Snapshot:
    pns: dict[str, SourcePN] = {}
    old_normalizations: dict[str, str] = {}

    def register(pn):
        norm = normalize(pn)
        previous = old_normalizations.setdefault(norm, pn)
        if previous != pn:
            raise MigrationError("多个旧 PN 归一后冲突，需人工确认别名，不自动合并")
        pns.setdefault(norm, SourcePN(norm, pn))
        return norm

    for row in catalog:
        norm = register(row["pn_norm"])
        fields = {
            name: row.get(name) or ""
            for name in ("brand", "category_major", "category_minor", "description")
        }
        if any(len(fields[name]) > 100 for name in ("brand", "category_major", "category_minor")):
            raise MigrationError("旧品牌或品类超过新字段长度，请先提供映射，不自动截断")
        pns[norm] = SourcePN(norm, row.get("pn_display") or norm, **fields)
    for row in metadata:
        norm = register(row["pn_norm"])
        if row.get("description"):
            pns[norm] = SourcePN(**{**asdict(pns[norm]), "description": row["description"]})
    images = []
    for row in media:
        norm = register(row["pn_norm"])
        if len(row["original_name"]) > 255 or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"]):
            raise MigrationError("旧图片文件名超长或SHA256格式错误，请先核对映射")
        images.append(
            SourceImage(
                source_id=str(row["media_id"]),
                pn_norm=norm,
                object_key=row["object_key"],
                filename=row["original_name"],
                mime_type=row["mime_type"],
                sha256=row["sha256"],
                size=row["size_bytes"],
                provider=row["storage_provider"],
                kind=row["kind"],
                position=row["position"],
            )
        )
    opening = []
    for row in accounts:
        norm = register(row["pn_norm"])
        if row["condition"] != "bad" or row["quantity"] < 0:
            raise MigrationError("旧数量账包含未知好坏件或负余额，不能自动迁移")
        opening.append(
            SourceAccount(
                str(row["account_id"]), norm, row["head"], row["quantity"], row["description"] or ""
            )
        )
    return Snapshot(tuple(pns[k] for k in sorted(pns)), tuple(images), tuple(opening))


def read_image(root: Path, image: SourceImage, *, provider: str) -> tuple[bytes, ImageInfo]:
    """旧文件卷必须只读挂载。拒绝绝对路径、目录穿越和任何符号链接。"""
    if image.provider != provider:
        raise MigrationError("旧文件存储类型与显式 --legacy-provider 不符")
    if not image.object_key or "\\" in image.object_key:
        raise MigrationError("旧图片路径不安全")
    key = PurePosixPath(image.object_key)
    if key.is_absolute() or any(p in {"..", "."} for p in image.object_key.split("/")):
        raise MigrationError("旧图片路径不安全")
    root = root.resolve(strict=True)
    path = root
    for part in key.parts:
        path /= part
        if path.is_symlink():
            raise MigrationError("旧图片路径不能经过符号链接")
    if not path.is_file() or root not in path.resolve().parents:
        raise MigrationError("旧图片缺失或不在只读文件根目录内")
    if image.size <= 0 or image.size > 20 * 1024 * 1024 or path.stat().st_size != image.size:
        raise MigrationError("旧图片大小与文件记录不符或超过 20 MiB")
    with path.open("rb") as stream:
        data = stream.read(20 * 1024 * 1024 + 1)
    info = inspect_image(data, image.mime_type)
    if info.sha256 != image.sha256 or info.bytes != image.size:
        raise MigrationError("旧图片 SHA256 或大小与文件记录不符")
    return data, info


def validate_files(snapshot: Snapshot, root: Path, provider: str) -> dict:
    """预检读取每张原图，但只保留统计，不在内存累积整批图片。"""
    seen = set()
    bytes_total = 0
    for image in snapshot.images:
        _, info = read_image(root, image, provider=provider)
        seen.add((image.pn_norm, info.sha256))
        bytes_total += info.bytes
    refs = Counter(image.pn_norm for image in snapshot.images)
    unique = Counter(pn for pn, sha in seen)
    amounts = Counter()
    for row in snapshot.accounts:
        amounts[row.pn_norm] += row.quantity
    return {
        "per_pn": [
            {
                "pn": pn.pn_norm,
                "image_references": refs[pn.pn_norm],
                "unique_images": unique[pn.pn_norm],
                "opening_bad_quantity": amounts[pn.pn_norm],
            }
            for pn in snapshot.pns
        ],
        "source_pns": len(snapshot.pns),
        "source_images": len(snapshot.images),
        "unique_pn_images": len(seen),
        "source_bytes": bytes_total,
        "source_accounts": len(snapshot.accounts),
        "opening_bad_quantity": sum(row.quantity for row in snapshot.accounts),
        "opening_good_quantity": 0,
        "source_fingerprint": snapshot.fingerprint,
    }
