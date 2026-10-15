"""研究执行场景显式准备人工请求；建档场景不调用这些夹具。"""

from uuid import uuid4

from sqlalchemy import select

from app.agents.jobs import enqueue_research
from app.models import User


def request_body(**changes):
    return {
        "request_id": str(uuid4()),
        "capabilities": ["text", "images"],
        "budget_tokens": 100000,
        "max_searches": 2,
        **changes,
    }


def request_research(client, pn_id, **changes):
    result = client.post(f"/api/pn/{pn_id}/refill", json=request_body(**changes))
    assert result.status_code == 202, result.text
    return result.json()


def enqueue_manual(session, pn, **changes):
    # 并发池夹具每个商品由独立员工点击，符合每人一个活动请求的规则。
    username = f"research-{pn.id}"
    actor = session.scalar(select(User).where(User.username == username))
    if actor is None:
        actor = User(
            username=username,
            password_hash="fixture-disabled-login",
            active=True,
            role="user",
            display_name="合成人工研究员",
        )
        session.add(actor)
        session.flush()
    return enqueue_research(
        session,
        pn,
        actor_id=actor.id,
        request_id=uuid4(),
        capabilities=["text", "images"],
        budget_tokens=100000,
        **changes,
    )
