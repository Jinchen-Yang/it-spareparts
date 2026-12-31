"""Compare the live schemas with this release. Older backups have a separate policy."""

from .revision import ReleaseError

# Pinned in the tagged deployment package. CI checks both Alembic graphs independently.
PUBLIC_HEAD = "8a7ee280df36"
SHOP_HEAD = "0042_xgj_multi_shop_listings"

# Each scalar subquery rejects multiple rows. With no row psql returns an empty field.
# Read both heads and the cutover marker from the same PostgreSQL statement snapshot.
VERSIONS = """SELECT
    (SELECT version_num FROM public.alembic_version),
    (SELECT version_num FROM shop.alembic_version),
    (SELECT count(*) FROM unified.cycle_cutover)"""
STATUS = VERSIONS + ", (SELECT count(*) FROM shop.cycle_sell_listing WHERE part_id IS NULL)"
PSQL = ("psql", "-XwAt", "-v", "ON_ERROR_STOP=1", "-U", "installer", "-d", "itsp_unified", "-c")


def check_versions(public: str, shop: str, cutovers: str) -> None:
    if public != PUBLIC_HEAD:
        raise ReleaseError("Database public head differs from release")
    if shop != SHOP_HEAD:
        raise ReleaseError("Database shop head differs from release")
    if cutovers != "1":
        raise ReleaseError("Expected a single cutover record")
