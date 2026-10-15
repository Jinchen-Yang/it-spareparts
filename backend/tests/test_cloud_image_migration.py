"""既有图库升级只补编号与安全显示名，保留对象 key 和内容。"""

from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from app.models import PN, Image, now_utc
from app.services.image_names import image_filename

pytestmark = pytest.mark.postgres


def test_existing_images_get_actual_safe_pn_names_and_independent_counters(
    postgres_database, users
):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    # 先在空队列时退至0020，再构造旧图库；0021禁止丢弃待投影事件。
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0020_manual_research")
        connection.commit()
    names = [' .PN/\\:*?"<>|\t设备 .', "型号" * 100, " . ", "EMPTY"]
    original = {}
    pn_ids = []
    with postgres_database.sessions.begin() as session:
        for index, name in enumerate(names):
            pn = PN(pn_norm=f"MIGRATION-{index}", pn_display=name, created_by=users["admin"].id)
            session.add(pn)
            session.flush()
            pn_ids.append(pn.id)
            for number in range(1, 4 if index == 0 else 2 if index < 3 else 1):
                image = Image(
                    pn_id=pn.id,
                    file_no=number,
                    filename="old-name.png",
                    original_filename="old",
                    oss_key=f"img/{pn.id}/old-{number}.png",
                    width=1,
                    height=1,
                    bytes=100,
                    content_type="image/png",
                    sha256=f"{number:064x}",
                    source="upload",
                    status="deleted" if number == 2 else "gallery",
                    created_at=now_utc() + timedelta(seconds=number),
                )
                session.add(image)
                session.flush()
                original[image.id] = image.oss_key
    with postgres_database.engine.connect() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0003_images_queue")
        command.upgrade(config, "head")
        connection.commit()
    with postgres_database.sessions() as session:
        for pn_id, expected_next in zip(pn_ids, [4, 2, 2, 1]):
            pn = session.get(PN, pn_id)
            assert pn.next_image_no == expected_next
            images = session.scalars(
                select(Image).where(Image.pn_id == pn_id).order_by(Image.file_no)
            ).all()
            assert [image.file_no for image in images] == list(range(1, expected_next))
            for image in images:
                assert image.filename == image_filename(pn, image.file_no, "png")
                assert len(image.filename.encode()) < 255
                assert image.oss_key == original[image.id]
                assert image.original_filename == ""
