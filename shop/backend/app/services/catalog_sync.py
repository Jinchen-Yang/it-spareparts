"""全量只读快照同步入口；每批最多 100 个 PN，全部写入发生在本系统。"""

import sys

from app.services.itsp_catalog import main

if __name__ == "__main__":
    if "--pn-id" not in sys.argv and "--all" not in sys.argv:
        sys.argv.append("--all")
    main()
