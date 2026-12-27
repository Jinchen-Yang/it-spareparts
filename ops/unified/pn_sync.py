"""Manual PN refresh, streamed to the running unified shop container."""

import json
import sys


def main():
    from app.config import get_settings
    from app.db import Database
    from app.services.pn_master_sync import run_sync

    settings = get_settings()
    if not settings.unified_mode or not (
        settings.pn_master_write_through or settings.pn_master_follow_merges
    ):
        print("PN sync disabled. Check unified mode and the shop PN master switches.", file=sys.stderr)
        return 1

    database = Database(settings)
    try:
        # Each invocation rewinds the overlap window. Finish all pages in one run.
        result = run_sync(database.sessions, settings, max_pages=None)
    finally:
        database.dispose()

    status = result["status"]
    # The original error can contain connection details. Emit only status and counters.
    summary = {key: value for key, value in result.items() if type(value) in (int, float)}
    summary["status"] = status if status in ("completed", "current", "busy", "unconfigured", "failed") else "unknown"
    print(json.dumps(summary, sort_keys=True))
    return 0 if status in ("completed", "current") else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as failure:
        sys.exit(f"PN sync failed ({type(failure).__name__})")
