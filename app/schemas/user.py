from datetime import datetime
from enum import Enum

from pydantic import BaseModel

from app.core.i18n import SupportedLocale


class PlanEnum(str, Enum):
    FREE = "free"
    BASIC = "basic"
    PREMIUM = "premium"


class PlanLimits:
    """Centralized plan limits — single source of truth."""

    QUESTIONS: dict[PlanEnum, int] = {
        PlanEnum.FREE: 3,       # per week
        PlanEnum.BASIC: 100,    # per month
        PlanEnum.PREMIUM: 1000, # per month
    }

    @classmethod
    def get_question_limit(cls, plan: PlanEnum) -> int:
        return cls.QUESTIONS[plan]


class UserProfile(BaseModel):
    id: str
    email: str
    avatar_url: str | None = None
    plan: PlanEnum = PlanEnum.FREE
    chamber_level: int = 1
    question_count: int = 0
    last_reset_at: datetime | None = None
    stripe_customer_id: str | None = None
    subscription_status: str = "free"
    subscription_provider: str | None = None
    current_period_end: datetime | None = None
    preferred_locale: SupportedLocale | None = None
