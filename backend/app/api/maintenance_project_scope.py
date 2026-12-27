"""HTTP adapters for stable maintenance project access and directory scope."""

from fastapi import Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.security import UserContext, get_current_user_context
from app.services.maintenance_project_access import (
    MaintenanceProjectForbidden,
    MaintenanceProjectNotFound,
    enforce_maintenance_project_access as check_maintenance_project_access,
    resolve_visible_project_ids as resolve_visible_project_ids,
)


def enforce_maintenance_project_access(
    db: Session,
    *,
    project_id: str,
    ctx: UserContext,
) -> None:
    """Require an existing parent and row access for direct project reads/writes."""

    try:
        check_maintenance_project_access(db, project_id=project_id, ctx=ctx)
    except MaintenanceProjectNotFound as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except MaintenanceProjectForbidden as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


def require_maintenance_project_access(
    project_id: str = Path(..., min_length=1, max_length=36),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_current_user_context),
) -> None:
    enforce_maintenance_project_access(
        db,
        project_id=project_id,
        ctx=ctx,
    )
