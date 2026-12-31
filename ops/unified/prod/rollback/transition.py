"""Switch stacks without running the two writer sets concurrently."""

from __future__ import annotations

import json
import logging

from .host import Host, SwitchError, read_snapshot, sync_directory, write_journal
from .legacy import verify_instances
from .plan import Plan, inventory
from .task_state import deployment_hash

LOG = logging.getLogger("rollback")
JOURNAL = "rollback.pending.json"


def confirm(plan: Plan, approved: str) -> None:
    if approved != plan.digest:
        raise SwitchError("reviewed plan differs from current state")


def verify_release(host: Host, plan: Plan) -> None:
    if deployment_hash(host.state) != plan.release_hash:
        raise SwitchError("Release receipt or task activation changed since approval")


def diagnostic(error: BaseException) -> str:
    return str(error) if isinstance(error, SwitchError) else type(error).__name__


def finish(host: Host, plan: Plan) -> None:
    """A removed journal is not committed until its directory is durable."""
    journal = host.state / JOURNAL
    try:
        journal.unlink()
        sync_directory(host.state)
    except (OSError, KeyboardInterrupt):
        # Preserve the original approval for compensation or a repeat --recover.
        if not journal.exists() and not journal.is_symlink():
            write_journal(journal, plan.serialize())
        raise


def verify_legacy(host: Host, plan: Plan, *, active: bool) -> None:
    """Check both ID and name so a replacement cannot escape the writer barrier."""
    for container_id, name in plan.legacy.items():
        item = host.inspect(name)
        expected = item.ready if active else item.stopped
        if item.id != container_id or not expected:
            raise SwitchError(f"legacy state mismatch: {name}")
    for container_id, name in plan.retained.items():
        item = host.inspect(name)
        if item.id != container_id or not item.ready:
            raise SwitchError(f"standby changed: {name}")
    verify_instances(host, plan.legacy, plan.retained, active=active)


def verify_unified(host: Host, plan: Plan, *, active: bool) -> None:
    verify_release(host, plan)
    database, current = inventory(host.project())
    if database != plan.database or current != (plan.unified if active else {}):
        raise SwitchError("unified running set mismatch")


def switch(host: Host, plan: Plan) -> None:
    LOG.info("stage=stop_unified")
    host.install_cron(plan.paused_cron)
    for container_id in reversed(plan.unified):
        host.stop(container_id)
    verify_unified(host, plan, active=False)
    verify_legacy(host, plan, active=False)

    LOG.info("stage=start_previous")
    for container_id in plan.legacy:
        host.start(container_id)
    host.wait_ready(list(plan.legacy))
    verify_legacy(host, plan, active=True)
    verify_unified(host, plan, active=False)

    LOG.info("stage=switch")
    host.route(plan.old_route)
    host.probe(plan.public_host, plan.shop_host, legacy=True)
    verify_legacy(host, plan, active=True)
    verify_unified(host, plan, active=False)
    host.install_cron(plan.old_cron)


def restore(host: Host, plan: Plan) -> None:
    """Idempotent for a partial stop, partial start or an interrupted compensation."""
    LOG.info("stage=recover")
    if host.cron() != plan.paused_cron:
        host.install_cron(plan.paused_cron)
    for container_id in reversed(plan.legacy):
        host.stop(container_id)
    verify_legacy(host, plan, active=False)
    # A previously interrupted deployment may have left a separate migrator running.
    database, running = inventory(host.project())
    if database != plan.database or not running.keys() <= plan.unified.keys():
        raise SwitchError("unified deployment changed during recovery")
    verify_release(host, plan)
    for container_id in plan.unified:
        host.start(container_id)
    host.wait_ready(list(plan.unified))
    verify_legacy(host, plan, active=False)
    host.route(plan.live_route)
    host.probe(plan.public_host, plan.shop_host, legacy=False)
    verify_unified(host, plan, active=True)
    verify_legacy(host, plan, active=False)
    host.install_cron(plan.live_cron)
    verify_legacy(host, plan, active=False)
    finish(host, plan)
    LOG.info("stage=recovered")


def recover(host: Host, approved: str) -> None:
    pending = read_snapshot(host.state / JOURNAL)
    try:
        plan = Plan(**json.loads(pending))
    except (ValueError, TypeError):
        raise SwitchError("invalid recovery journal") from None
    confirm(plan, approved)
    verify_release(host, plan)
    host.validate(plan.live_route)
    restore(host, plan)


def execute(host: Host, plan: Plan, approved: str) -> None:
    confirm(plan, approved)
    verify_release(host, plan)
    journal = host.state / JOURNAL
    if journal.exists() or journal.is_symlink():
        raise SwitchError("pending rollback requires recovery")
    verify_legacy(host, plan, active=False)
    write_journal(journal, plan.serialize())
    try:
        switch(host, plan)
        finish(host, plan)
    except (Exception, KeyboardInterrupt) as error:
        LOG.error("stage=failed")
        try:
            if not journal.is_file() or journal.is_symlink():
                raise SwitchError("rollback journal unavailable, keep writes frozen")
            restore(host, plan)
        except (Exception, KeyboardInterrupt) as recovery_error:
            LOG.error("stage=partial")
            raise SwitchError(
                f"ROLLBACK_FAILED_PARTIAL: {diagnostic(error)}. Recovery required: {diagnostic(recovery_error)}"
            ) from recovery_error
        raise SwitchError(f"ROLLBACK_FAILED: {diagnostic(error)}. unified restored") from error
    LOG.info("stage=complete")
