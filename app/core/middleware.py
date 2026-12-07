from fastapi import Depends, HTTPException, Request, status
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.schemas.user import PlanEnum, PlanLimits


class QuotaMiddleware(BaseHTTPMiddleware):
    """Validates plan quota before RAG operations."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        # Note: In FastAPI, middleware runs before routing dependencies,
        # so we don't have access to `Depends(get_current_user)` here directly.
        # Quota enforcement is handled directly in the endpoints/use cases.
        return await call_next(request)


def check_plan_quota(plan: PlanEnum, current_usage: int) -> None:
    """Raise 429 if user exceeded their plan's question quota."""
    limit = PlanLimits.get_question_limit(plan)
    if current_usage >= limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Question limit reached ({limit}) for plan '{plan.value}'",
        )
