"""Atomic project master and viewer updates in the caller's transaction."""

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.services import maintenance_project_assignments as assignments
from app.services import maintenance_project_catalog as catalog
from app.services import maintenance_workbook_state


def patch_project(
    db: Session,
    *,
    project_id: str,
    version: int,
    updates: dict,
    visible_usernames: list[str] | None,
    reason: str,
    operated_by: str,
    reauthorize: Callable[[], None],
) -> dict | None:
    if updates:
        # 改名时先锁新名称，再锁工作簿状态和项目。同步名单复用这两行。
        result = catalog.apply_master_updates(
            db, project_id=project_id, version=version, updates=updates,
            reason=reason, operated_by=operated_by, reauthorize=reauthorize,
        )
        if result is None:
            return None
        project, state, master_changed = result
        if visible_usernames is None:
            return catalog.project_dict(project)
    elif visible_usernames is not None:
        # 单改名单也要在持锁后刷新已有实体，再核对提交版本。
        project, state = catalog._lock_project_for_master_write(
            db, project_id=project_id, reauthorize=reauthorize,
        )
        if project is None or state is None:
            return None
        if project.version != version:
            raise catalog.MaintenanceProjectCatalogConflict(
                f"项目主档已被他人修改（当前版本 {project.version}），请刷新后重试"
            )
        master_changed = False
    else:
        return None

    viewers, viewers_changed = assignments.sync_project_viewers(
        db, project_id=project_id, usernames=visible_usernames,
        operated_by=operated_by, reason=reason,
    )
    # 主档有变化时已升版，名单变更只在主档未变时负责升版。
    if viewers_changed and not master_changed:
        project.version += 1
        maintenance_workbook_state.bump_locked_workbook_revision(db, state=state)
        db.flush()
    return {**catalog.project_dict(project), "visible_usernames": viewers}
