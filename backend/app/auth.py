from datetime import datetime, timezone
import hmac
from typing import Any
from fastapi import Header, HTTPException, status
from supabase import Client, create_client

from .config import settings
from .security import obter_estado_2fa_banco, validar_token_assinado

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
        user_id = str(payload.get("sub") or "")
        jti = str(payload.get("jti") or "")
        versao_token = int(payload.get("ver") or 1)
        if not payload.get("mfa") or not user_id or not jti:
            raise ValueError("Sessao sem 2FA verificado.")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessao invalida, expirada ou sem autenticacao de dois fatores (2FA).",
        ) from exc

    sb = get_supabase()
    try:
        # 1. Valida sessao persistida no banco (sobrevive a reinicios e multiplos workers - M3)
        sess_res = (
            sb.table("seguranca_sessoes")
            .select("jti, user_id, revogado, expira_em, sessao_versao")
            .eq("jti", jti)
            .eq("tipo", "session")
            .limit(1)
            .execute()
        )
        sess = (sess_res.data or [None])[0]
        if not sess or sess.get("revogado") or str(sess.get("user_id")) != user_id:
            raise ValueError("Sessao revogada ou inexistente.")
        exp_str = str(sess.get("expira_em") or "")
        if exp_str:
            exp_dt = datetime.fromisoformat(exp_str.replace("Z", "+00:00"))
            if exp_dt < datetime.now(timezone.utc):
                raise ValueError("Sessao expirada no banco.")

        # 2. Valida versao de sessao e existencia real do usuario no Auth (M4)
        est_2fa = obter_estado_2fa_banco(sb, user_id)
        if int(est_2fa.get("sessao_versao") or 1) != versao_token:
            raise ValueError("Versao de sessao invalidada.")

        user_resp = sb.auth.admin.get_user_by_id(user_id)
        auth_user = getattr(user_resp, "user", None)
        if not auth_user or not getattr(auth_user, "id", None):
            raise ValueError("Usuario removido.")
        email_real = str(getattr(auth_user, "email", None) or payload.get("email") or "").strip().lower()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sessao invalida, revogada ou usuario inativo.",
        ) from exc

    return {
        "id": user_id,
        "email": email_real,
        "mfa": True,
        "jti": jti,
        "exp": int(payload.get("exp") or 0),
    }


def exigir_worker_autenticado(
    x_worker_token: str | None = Header(default=None),
) -> None:
    if not settings.worker_shared_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WORKER_SHARED_SECRET nao configurado no servidor.",
        )
    if not x_worker_token:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token de worker ausente.",
        )
    # Compara em bytes UTF-8 para nunca gerar TypeError 500 com caracteres nao-ASCII (B4)
    recebido_bytes = x_worker_token.encode("utf-8", errors="surrogatepass")
    esperado_bytes = settings.worker_shared_secret.encode("utf-8", errors="surrogatepass")
    if not hmac.compare_digest(recebido_bytes, esperado_bytes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token de worker invalido.",
        )
