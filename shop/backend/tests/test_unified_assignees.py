"""D-0085。只在测试 schema 模拟已开通商城的实名 UUID 视图。"""

from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from test_cycle_sell import _product

from app.agents.jobs import claim_research, owned_research
from app.agents.manual_requests import finalize_revoked, request_manual
from app.api.catalog_tasks import assignees
from app.api.users import list_users
from app.models import PN, AgentJob, StockTxn, User, now_utc
from app.services import catalog_tasks, cloud_service, cycle_sell
from app.services.xianguanjia import HeldPublisher

pytestmark = pytest.mark.postgres


def enable(database, settings, active, bridge=None):
    database.configure_inventory(
        settings.model_copy(update={"unified_mode": True, "nocodb_bridge_actor_id": bridge})
    )
    database.sessions.configure(
        bind=database.engine.execution_options(
            schema_translate_map={"unified": database.test_schema}
        )
    )
    with database.sessions.begin() as session:
        session.execute(text("CREATE TABLE active_shop_users (id uuid PRIMARY KEY)"))
        for uid in active:
            session.execute(text("INSERT INTO active_shop_users VALUES (:uid)"), {"uid": uid})


def test_assign_and_lookup_require_a_person(postgres_settings, postgres_database, users):
    admin, staff = users["admin"].id, users["staff"].id
    pn_id = _product(postgres_database, users)
    bridge = uuid4()
    with postgres_database.sessions.begin() as session:
        session.add(User(id=bridge, username="bridge", display_name="桥接", password_hash="!"))
    enable(postgres_database, postgres_settings, [admin, bridge], bridge)
    with postgres_database.sessions() as session:
        assert [item["id"] for item in assignees(session, None)["items"]] == [admin]
        people = list_users(session, None)
        assert people.total == 1 and people.items[0].id == admin
        pn = session.get(PN, pn_id)
        for excluded in (staff, bridge):
            with pytest.raises(HTTPException) as error:
                catalog_tasks.assign(session, pn, admin, excluded, 0)
            assert error.value.status_code == 409
        assert catalog_tasks.assign(session, pn, admin, admin, 0).assignee_id == admin


def test_operator_replacement_does_not_duplicate_stock(postgres_settings, postgres_database, users):
    sessions = postgres_database.sessions
    admin, staff = users["admin"].id, users["staff"].id
    _product(postgres_database, users)
    publisher = HeldPublisher()
    args = dict(unit_id=1, part_id=42, qty=2, condition_bucket="good", schema_version=2)
    posted, waiting = uuid4(), uuid4()
    cycle_sell.set_operator(sessions, staff, publisher)
    assert cycle_sell.receive(sessions, publisher, delivery_id=posted, **args).status == "applied"
    enable(postgres_database, postgres_settings, [admin])
    assert cycle_sell.receive(sessions, publisher, delivery_id=posted, **args).status == "unchanged"
    result = cycle_sell.receive(sessions, publisher, delivery_id=waiting, **args)
    assert (result.status, result.block_code) == ("blocked", "missing_operator")
    with pytest.raises(HTTPException) as error:
        cycle_sell.set_operator(sessions, staff, publisher)
    assert error.value.status_code == 422
    cycle_sell.set_operator(sessions, admin, publisher)
    replay = cycle_sell.receive(sessions, publisher, delivery_id=waiting, **args)
    assert replay.status == "unchanged"
    with sessions() as session:
        rows = session.scalars(select(StockTxn)).all()
        assert len(rows) == 2
        assert {r.external_reference: r.operator_id for r in rows} == {
            str(posted): staff,
            str(waiting): admin,
        }


def test_legacy_manual_request_is_not_a_new_authorization(
    postgres_settings, postgres_database, users
):
    staff = users["staff"].id
    pn_id = _product(postgres_database, users)
    other = _product(postgres_database, users, name="NEXT", part_id=43)

    def enqueue(session, pn, actor):
        return request_manual(
            session,
            session.get(PN, pn),
            actor_id=actor,
            request_id=uuid4(),
            capabilities=["text"],
            settings=postgres_settings,
        )[0]

    with postgres_database.sessions.begin() as session:
        job = enqueue(session, pn_id, staff)
        next_job = enqueue(session, other, users["admin"].id)
    enable(postgres_database, postgres_settings, [users["admin"].id])
    with postgres_database.sessions.begin() as session:
        assert claim_research(session, 0.8).id == next_job.id
        current = session.get(AgentJob, job.id)
        assert current.status == "queued"
        with pytest.raises(HTTPException) as error:
            enqueue(session, pn_id, staff)
        assert error.value.status_code == 403
        session.execute(text("INSERT INTO active_shop_users VALUES (:uid)"), {"uid": staff})
        assert claim_research(session, 0.8).id == current.id


def test_unbound_old_lease_is_frozen_until_account_decision(
    postgres_settings, postgres_database, users, monkeypatch
):
    staff = users["staff"].id
    pn_id = _product(postgres_database, users)
    sessions = postgres_database.sessions
    with sessions.begin() as session:
        request_manual(
            session,
            session.get(PN, pn_id),
            actor_id=staff,
            request_id=uuid4(),
            capabilities=["text"],
            settings=postgres_settings,
        )
        claim = claim_research(session, 0.8)
    enable(postgres_database, postgres_settings, [])
    expired = now_utc() + timedelta(hours=1)
    with sessions.begin() as session:
        assert owned_research(session, claim) is None
        assert not finalize_revoked(session, claim)
    monkeypatch.setattr(
        cloud_service,
        "public_status",
        lambda _: {"state": "paused", "message": "暂停", "reason_code": "test"},
    )
    assert cloud_service.park_expired_jobs(sessions, now=expired) == 0
    with sessions.begin() as session:
        assert claim_research(session, 0.8, now=expired) is None
        assert session.get(AgentJob, claim.id).status == "running"
        session.get(User, staff).active = False
        assert claim_research(session, 0.8, now=expired) is None
        assert session.get(AgentJob, claim.id).status == "cancelled"
