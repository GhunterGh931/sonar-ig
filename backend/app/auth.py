import hmac
from typing import Any
from fastapi import Header, HTTPException, status
from supabase import Client, create_client

from .config import settings
from .security import validar_token_assinado

_supabase_client: Client | None = None


def get_supabase() -> Client:
    global _supabase_client
    if not settings.supabase_configurado:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Supabase nao configurado no backend (.env).",
        )
    if _supabase_client is None:
        _supabase_client = create_client(
            settings.supabase_url,
            settings.supabase_service_role_key,
        )
    return _supabase_client


def exigir_usuario_autenticado(
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de autenticacao ausente.",
        )
    token = authorization.split(" ", 1)[1].strip()
    try:
        payload = validar_token_assinado(token, tipo_esperado="session")
        if not payload.get("mfa") or not payload.get("sub") or not payload.get("email"):
            raise ValueError("Sessao sem 2FA verificado.")
        return {
            "id": str(payload["sub"]),
            "email": str(payload["email"]).strip().lower(),
            "mfa": True,
            "jti": str(payload.get("jti") or ""),
            "exp": int(payload.get("exp") or 0),
        }
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessao invalida, expirada ou sem autenticacao de dois fatores (2FA).",
        ) from exc


def exigir_worker_autenticado(
    x_worker_token: str | None = Header(default=None),
) -> None:
    if not settings.worker_shared_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WORKER_SHARED_SECRET nao configurado no servidor.",
        )
    if not x_worker_token or not hmac.compare_digest(
        x_worker_token, settings.worker_shared_secret
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token de worker invalido.",
        )
