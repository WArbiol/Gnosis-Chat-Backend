from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from app.core.i18n import SupportedLocale, resolve_locale, t
from app.core.security import get_current_user
from app.schemas.user import UserProfile
from app.services import auth_service

router = APIRouter()

class ProfileUpdate(BaseModel):
    display_name: str | None = None
    avatar_url: str | None = None
    chamber_level: int | None = None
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

class VerifyPasscodeRequest(BaseModel):
    passcode: str

@router.post("/second-chamber/verify")
async def verify_second_chamber(
    request: VerifyPasscodeRequest,
    http_request: Request,
    current_user: UserProfile = Depends(get_current_user)
):
    locale = resolve_locale(
        preferred_locale=current_user.preferred_locale,
        accept_language=http_request.headers.get("accept-language"),
    )
    # 1. Fast local verification (typo-tolerant string check)
    cleaned_pass = request.passcode.lower().strip()
    is_valid_local = (
        ("paz" in cleaned_pass or "pas" in cleaned_pass or "pax" in cleaned_pass) and
        ("inverencial" in cleaned_pass or "inveremcial" in cleaned_pass) and
        ("jachin" in cleaned_pass or "jaquim" in cleaned_pass or "jakin" in cleaned_pass) and
        ("boaz" in cleaned_pass or "boas" in cleaned_pass)
    )
    
    # Define a pydantic model for JSON validation
    class PasscodeEvaluation(BaseModel):
        valid: bool
        reason: str

    if is_valid_local:
        evaluation = PasscodeEvaluation(valid=True, reason="Local verification passed.")
    else:
        # 2. Get LLM instance as a fallback
        from app.agents.nodes.utils import get_llm
        llm = get_llm()
        
        # 3. Call LLM to evaluate the passcode
        prompt = (
            "Você deve analisar se a resposta fornecida pelo usuário corresponde à saudação/passe sagrado:\n"
            "\"Paz Inverencial, Jachin Boaz\"\n\n"
            "Exemplos de respostas válidas (mesmo com erros de digitação, acentuação ou grafia):\n"
            "- pas inveremcial, jaquim boas\n"
            "- Pax Inverencial Jakin Boazz\n"
            "- Paz, Inverencial, Jachin, Boaz..\n"
            "- Paz Inverencial, Jachin Boaz\n"
            "- paz inverencial jachin boaz\n\n"
            "A resposta NÃO deve ser aceita se for completamente diferente ou não contiver a essência da saudação e das palavras Jachin/Boaz.\n\n"
            f"Resposta do usuário: \"{request.passcode}\"\n\n"
            "Retorne OBRIGATORIAMENTE um JSON estruturado com o seguinte formato:\n"
            "{\n"
            "  \"valid\": true ou false,\n"
            "  \"reason\": \"Breve explicação em português do porquê ser válido ou inválido\"\n"
            "}"
        )
        
        try:
            evaluation = await llm.generate_json(
                prompt=prompt,
                response_schema=PasscodeEvaluation,
                system_instruction="Você é um validador de passes sagrados gnósticos e deve retornar apenas JSON estruturado."
            )
        except Exception as e:
            # Fallback basic string matching if LLM fails
            cleaned_pass = request.passcode.lower().strip()
            is_valid = ("paz" in cleaned_pass or "pas" in cleaned_pass or "pax" in cleaned_pass) and \
                       ("inverencial" in cleaned_pass or "inveremcial" in cleaned_pass) and \
                       ("jachin" in cleaned_pass or "jaquim" in cleaned_pass or "jakin" in cleaned_pass) and \
                       ("boaz" in cleaned_pass or "boas" in cleaned_pass)
            evaluation = PasscodeEvaluation(
                valid=is_valid,
                reason="Fallback string matching used."
            )

    if evaluation.valid:
        # Update user's chamber_level to 2 in the database
        from app.core.dependencies import get_supabase_client
        client = get_supabase_client()
        client.table("users").update({"chamber_level": 2}).eq("id", current_user.id).execute()

        # Get updated user profile
        updated_profile = await auth_service.get_user_profile(current_user.id)
        return {
            "valid": True,
            "code": "ACCESS_GRANTED",
            "reason": t("second_chamber_granted", locale),
            "user": updated_profile.model_dump(),
        }
    else:
        return {
            "valid": False,
            "code": "INVALID_PASSCODE",
            "reason": t("second_chamber_invalid", locale),
        }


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

