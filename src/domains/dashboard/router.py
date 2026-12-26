from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlmodel.ext.asyncio.session import AsyncSession

from src.domains.dashboard.periods import build_period
from src.domains.dashboard.schemas import DashboardCharts, DashboardOverview, KpiPanel
from src.domains.dashboard.service import DashboardService
from src.shared.database import get_session
from src.shared.middleware.auth import CurrentUser
from src.shared.timezone import resolve_timezone

# Not module-gated on purpose: this is read-only and it aggregates across every
# other domain (sales, products, customers, inventory) — there's nothing
# meaningful left to restrict once every domain's own reads are open to any
# authenticated company member. The "dashboard" module key still exists in the
# frontend's module picker purely as a nav-visibility toggle
# (Sidebar/AppShell), not a backend permission.
router = APIRouter(prefix="/dashboard", tags=["dashboard"])

# IANA zone of the person looking ("America/Bogota"). Decides where each day
# starts and ends.
TimezoneName = Annotated[str | None, Query(alias="tz", max_length=64)]


def get_service(
    current_user: CurrentUser, session: Annotated[AsyncSession, Depends(get_session)]
) -> DashboardService:
    return DashboardService(session, current_user.company_id)


@router.get("/overview", response_model=DashboardOverview)
async def get_overview(
    service: Annotated[DashboardService, Depends(get_service)],
    first: Annotated[date | None, Query(alias="from")] = None,
    last: Annotated[date | None, Query(alias="to")] = None,
    tz: TimezoneName = None,
):
    """The whole dashboard for one period, both days included. Without dates,
    the current month so far."""
    return await service.overview(build_period(first, last, resolve_timezone(tz)))


@router.get("/kpis", response_model=KpiPanel)
async def get_kpis(service: Annotated[DashboardService, Depends(get_service)], tz: TimezoneName = None):
    return await service.kpis(resolve_timezone(tz))


@router.get("/charts", response_model=DashboardCharts)
async def get_charts(service: Annotated[DashboardService, Depends(get_service)], tz: TimezoneName = None):
    return await service.charts(resolve_timezone(tz))
