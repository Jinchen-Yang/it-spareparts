"""PN 主数据增量同步命令行入口；默认按已保存水位处理，直到追平或失败。"""

from app.services.pn_master_sync import main

if __name__ == "__main__":
    main()
