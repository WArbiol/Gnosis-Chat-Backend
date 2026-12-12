from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.i18n import SupportedLocale, resolve_locale
from app.core.security import get_current_user
from app.schemas.user import UserProfile
from app.services import auth_service

router = APIRouter()

class ProfileUpdate(BaseModel):
    display_name: str | None = None
    avatar_url: str | None = None
    preferred_locale: SupportedLocale | None = None

@router.get("/me", response_model=UserProfile)
async def get_me(current_user: UserProfile = Depends(get_current_user)) -> UserProfile:
    """Return the profile of the currently authenticated user."""
    # current_user from get_current_user only has ID and Email from the JWT token.
    # We fetch the full profile from the database here.
    return await auth_service.get_user_profile(current_user.id)

@router.patch("/me", response_model=UserProfile)
async def update_me(
    update_data: ProfileUpdate,
    current_user: UserProfile = Depends(get_current_user)
) -> UserProfile:
    """Update user profile fields."""
    from app.core.dependencies import get_supabase_client

    client = get_supabase_client()
    raw_fields = update_data.model_dump(exclude_unset=True)
    update_dict = {
        k: v
        for k, v in raw_fields.items()
        if v is not None or k == "preferred_locale"
    }

    if update_dict:
        try:
            client.table("users").update(update_dict).eq("id", current_user.id).execute()
        except Exception as update_err:
            err_msg = str(update_err)
            if "preferred_locale" in update_dict and (
                "preferred_locale" in err_msg or "PGRST204" in err_msg or "42703" in err_msg
            ):
                fallback_dict = {k: v for k, v in update_dict.items() if k != "preferred_locale"}
                if fallback_dict:
                    client.table("users").update(fallback_dict).eq("id", current_user.id).execute()
            else:
                raise

    return await auth_service.get_user_profile(current_user.id)



@router.post("/delete-account")
async def delete_account(
    http_request: Request,
    current_user: UserProfile = Depends(get_current_user),
):
    """Permanently delete user profile, conversation data, active Stripe subscription, and authentication record."""
    locale = resolve_locale(
        preferred_locale=current_user.preferred_locale,
        accept_language=http_request.headers.get("accept-language"),
    )
    return await auth_service.delete_user_account(current_user.id, locale=locale)

