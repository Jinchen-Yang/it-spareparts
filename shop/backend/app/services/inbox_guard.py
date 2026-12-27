"""旧票据仍属上传人；进入共享收件箱后禁止走旧登记/识别路径复用。"""

from fastapi import HTTPException
from sqlalchemy import select

from app.inbox_models import ImageInbox


def ticket_inbox(session, upload_id):
    return session.scalar(select(ImageInbox).where(ImageInbox.upload_id == upload_id))


def assert_not_inbox(session, upload_id):
    if ticket_inbox(session, upload_id) is not None:
        raise HTTPException(409, "图片已进入共享收件箱，请从收件箱继续处理")
