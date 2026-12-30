from datetime import datetime, timezone
import re
from typing import Any
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field

from .auth import (
    exigir_usuario_autenticado,
    exigir_worker_autenticado,
    get_supabase,
)
from .config import settings
from .security import (
    autenticar_senha_supabase,
    controle_brute_force,
    extrair_ip_cliente,
    gerar_qr_code_data_uri,
    gerar_segredo_totp,
    gerar_token_assinado,
    registro_revogacao,
    sanitizar_username_ig,
    validar_token_assinado,
    verificar_codigo_totp,
)

app = FastAPI(title=settings.app_name, version="0.4.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_origin_regex=r"^(chrome-extension://.*|moz-extension://.*|https://(www\.)?instagram\.com)$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Worker-Token"],
)

MAX_BODY_USUARIO_BYTES = 1 * 1024 * 1024  # 1 MB
MAX_BODY_WORKER_BYTES = 4 * 1024 * 1024   # 4 MB


@app.middleware("http")
async def adicionar_headers_e_limites_seguranca(request: Request, call_next):
    limite = (
        MAX_BODY_WORKER_BYTES
        if request.url.path.startswith("/api/worker/")
        else MAX_BODY_USUARIO_BYTES
    )
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > limite:
        return JSONResponse(
            status_code=413,
            content={"detail": "Payload excede o limite maximo permitido."},
        )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/auth"):
        response.headers["Cache-Control"] = "no-store"
    return response


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(StrictModel):
    email: str = Field(min_length=5, max_length=120)
    senha: str = Field(min_length=6, max_length=128)


class Verificar2FARequest(StrictModel):
    pre_auth_token: str = Field(min_length=10, max_length=2000)
    codigo: str = Field(min_length=6, max_length=12)


class CriarOrgRequest(StrictModel):
    nome: str = Field(min_length=2, max_length=80)
    plano: str = Field(default="interno", pattern="^(interno|starter|pro|agencia)$")
    modulos_ativos: list[str] = Field(default_factory=lambda: ["rastreador", "influenciadoras"], max_length=5)


class AdminCriarUsuarioRequest(StrictModel):
    email: str = Field(min_length=5, max_length=120)
    senha: str = Field(min_length=6, max_length=100)
    org_id: str = Field(min_length=2, max_length=64)
    papel: str = Field(default="membro", pattern="^(dono|admin|membro)$")


class AdminAtualizarOrgRequest(StrictModel):
    ativo: bool | None = None
    plano: str | None = Field(default=None, pattern="^(interno|starter|pro|agencia)$")
    modulos_ativos: list[str] | None = Field(default=None, max_length=5)


class CriarTarefaRequest(StrictModel):
    org_id: str = Field(min_length=2, max_length=64)
    modulo: str = Field(pattern="^(rastreador|influenciadoras)$")
    tipo_tarefa: str = Field(min_length=2, max_length=80)
    parametros: dict[str, Any] = Field(default_factory=dict)


class CriarPerfilRequest(StrictModel):
    username: str = Field(min_length=2, max_length=60)
    nome_marca: str | None = Field(default=None, max_length=120)
    tipo: str = Field(default="marca", pattern="^(marca|dono|concorrente)$")


class AtualizarPerfilRequest(StrictModel):
    username: str | None = Field(default=None, min_length=2, max_length=60)
    nome_marca: str | None = Field(default=None, max_length=120)
    tipo: str | None = Field(default=None, pattern="^(marca|dono|concorrente)$")
    monitorar: bool | None = None


class DecidirUsernameRequest(StrictModel):
    username: str = Field(min_length=2, max_length=60)
    status: str = Field(pattern="^(sugerida|aprovada|descartada|convidada|visitou)$")
    motivo_descarte: str | None = Field(default=None, max_length=300)


class ConfigConviteRequest(StrictModel):
    mensagem_oficial: str = Field(min_length=5, max_length=3000)
    marca: str = Field(default="Cheirin Bão", max_length=120)
    oferta: str = Field(
        default="nossa campanha de Natal, que vai dar um BYD 0KM de presente! 🎄🚗",
        max_length=400,
    )
    voucher: str = Field(default="R$ 150", max_length=60)
    whatsapp: str = Field(default="(35) 99885-5589", max_length=40)


MENSAGEM_CONVITE_PADRAO = "\n\n".join(
    [
        "Oi! Tudo bão? ☕🤎",
        "Somos da equipe Cheirin Bão! Gostamos muito do seu perfil e adoraríamos propor uma parceria com você!",
        "Queremos te convidar para visitar uma de nossas unidades e produzir um vídeo mostrando sua experiência, o ambiente e os sabores que experimentar, além de apresentar nossa campanha de Natal, que vai dar um BYD 0KM de presente! 🎄🚗",
        "Oferecemos um voucher de R$ 150 para consumir durante a visita, em troca da produção e publicação do vídeo em collab com nosso perfil.",
        "Se tiver interesse, entre em contato com a gente pelo WhatsApp: (35) 99885-5589.",
    ]
)


def _resolver_org_real(sb: Any, org_id: str) -> str:
    if org_id != "todas":
        return org_id
    orgs = (
        sb.table("organizacoes")
        .select("id")
        .eq("ativo", True)
        .order("criado_em")
        .limit(1)
        .execute()
        .data
    )
    return orgs[0]["id"] if orgs else "global"


def _ler_config_convite(sb: Any, org_id: str) -> dict[str, Any]:
    alvo = _resolver_org_real(sb, org_id)
    chave = f"config-convite-{alvo}"
    res = (
        sb.table("workers_status")
        .select("detalhes")
        .eq("worker_id", chave)
        .limit(1)
        .execute()
    )
    if res.data and isinstance(res.data[0].get("detalhes"), dict):
        det = res.data[0]["detalhes"]
        if det.get("mensagem_oficial"):
            return det
    return {
        "mensagem_oficial": MENSAGEM_CONVITE_PADRAO,
        "marca": "Cheirin Bão",
        "oferta": "nossa campanha de Natal, que vai dar um BYD 0KM de presente! 🎄🚗",
        "voucher": "R$ 150",
        "whatsapp": "(35) 99885-5589",
    }


class AtualizarInfluenciadoraRequest(StrictModel):
    status: str = Field(pattern="^(sugerida|aprovada|descartada|convidada|visitou)$")
    motivo_descarte: str | None = Field(default=None, max_length=300)


class WorkerHeartbeatRequest(BaseModel):
    worker_id: str = Field(min_length=2, max_length=100)
    org_id: str | None = Field(default=None, max_length=64)
    nome_maquina: str = Field(min_length=1, max_length=120)
    sistema_operacional: str = Field(default="desconhecido", max_length=80)
    status: str = Field(default="online", pattern="^(online|ocupado|pausado|offline)$")
    detalhes: dict[str, Any] = Field(default_factory=dict)


class WorkerProgressoRequest(BaseModel):
    progresso: int = Field(default=10, ge=0, le=100)
    log_resumo: str = Field(default="", max_length=500)
    resultado: dict[str, Any] = Field(default_factory=dict)


class WorkerConcluirRequest(BaseModel):
    status: str = Field(pattern="^(concluida|erro)$")
    progresso: int = Field(default=100, ge=0, le=100)
    log_resumo: str = Field(default="", max_length=1000)
    resultado: dict[str, Any] = Field(default_factory=dict)


class WorkerInfluenciadoraItem(BaseModel):
    username: str = Field(min_length=2, max_length=60)
    nome: str | None = Field(default=None, max_length=160)
    seguidores: int | None = Field(default=None, ge=0, le=500_000_000)
    mediana_views: int | None = Field(default=None, ge=0, le=500_000_000)
    nota_ia: int | None = Field(default=None, ge=0, le=100)
    justificativa_ia: str | None = Field(default=None, max_length=2000)
    convite_sugerido: str | None = Field(default=None, max_length=3000)
    status: str | None = Field(default=None, pattern="^(sugerida|aprovada|descartada|convidada|visitou)$")
    motivo_descarte: str | None = Field(default=None, max_length=300)
    origem: str = Field(default="hibrido", max_length=40)


class WorkerLoteInfluenciadorasRequest(BaseModel):
    org_id: str = Field(min_length=2, max_length=64)
    itens: list[WorkerInfluenciadoraItem] = Field(default_factory=list, max_length=500)


def _eh_super_admin(usuario: dict[str, Any]) -> bool:
    return (usuario.get("email") or "").strip().lower() in settings.super_admin_emails


def _exigir_super_admin(usuario: dict[str, Any]) -> None:
    if not _eh_super_admin(usuario):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito ao administrador da plataforma.",
        )


def _garantir_membro(
    sb: Any, org_id: str, usuario: dict[str, Any]
) -> dict[str, Any]:
    if _eh_super_admin(usuario):
        if org_id == "todas":
            return {
                "org_id": "todas",
                "papel": "gerente",
                "organizacoes": {
                    "id": "todas",
                    "nome": "Todas as agencias",
                    "plano": "agencia",
                    "modulos_ativos": ["rastreador", "influenciadoras"],
                    "ativo": True,
                },
            }
        org_res = (
            sb.table("organizacoes")
            .select("id, nome, plano, modulos_ativos, ativo")
            .eq("id", org_id)
            .limit(1)
            .execute()
        )
        org = (org_res.data or [None])[0]
        if not org:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Organizacao nao encontrada.",
            )
        return {"org_id": org_id, "papel": "gerente", "organizacoes": org}

    membro = (
        sb.table("membros_organizacao")
        .select("org_id, papel, organizacoes(id, nome, plano, modulos_ativos, ativo)")
        .eq("org_id", org_id)
        .eq("user_id", usuario["id"])
        .limit(1)
        .execute()
    )
    if not membro.data:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Sem permissao nesta organizacao.",
        )
    return membro.data[0]


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "app": settings.app_name,
        "env": settings.app_env,
        "supabase_configurado": settings.supabase_configurado,
        "seguranca_2fa": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/auth/login")
def auth_login(body: LoginRequest, request: Request) -> dict[str, Any]:
    ip = extrair_ip_cliente(request)
    email = body.email.strip().lower()
    controle_brute_force.verificar_bloqueio(ip, email)

    user = autenticar_senha_supabase(email, body.senha)
    if not user:
        bloqueou, restantes = controle_brute_force.registrar_falha(ip, email)
        if bloqueou:
            mins = max(1, settings.login_bloqueio_segundos // 60)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Muitas tentativas de senha incorreta. Acesso bloqueado por {mins} minutos.",
                headers={"Retry-After": str(settings.login_bloqueio_segundos)},
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"E-mail ou senha invalidos. Tentativas restantes antes do bloqueio de 5 min: {restantes}.",
        )

    controle_brute_force.limpar_falhas(ip, email)
    sb = get_supabase()
    admin_user = sb.auth.admin.get_user_by_id(user["id"]).user
    app_meta = dict(getattr(admin_user, "app_metadata", None) or {})
    totp_enabled = bool(app_meta.get("totp_enabled") and app_meta.get("totp_secret"))

    pre_auth_token = gerar_token_assinado(
        {
            "typ": "pre_auth",
            "sub": user["id"],
            "email": user["email"],
            "setup": not totp_enabled,
        },
        ttl_segundos=300,
    )

    if not totp_enabled:
        segredo = app_meta.get("totp_pending_secret") or gerar_segredo_totp()
        if app_meta.get("totp_pending_secret") != segredo:
            app_meta["totp_pending_secret"] = segredo
            sb.auth.admin.update_user_by_id(user["id"], {"app_metadata": app_meta})
        qr_data_uri = gerar_qr_code_data_uri(user["email"], segredo, issuer=settings.app_name)
        return {
            "requires_2fa": True,
            "requires_2fa_setup": True,
            "pre_auth_token": pre_auth_token,
            "email": user["email"],
            "qr_code_data_uri": qr_data_uri,
            "chave_manual": segredo,
        }

    return {
        "requires_2fa": True,
        "requires_2fa_setup": False,
        "pre_auth_token": pre_auth_token,
        "email": user["email"],
    }


@app.post("/api/auth/2fa/verificar")
def auth_verificar_2fa(body: Verificar2FARequest, request: Request) -> dict[str, Any]:
    ip = extrair_ip_cliente(request)
    try:
        pre = validar_token_assinado(body.pre_auth_token, tipo_esperado="pre_auth")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Etapa de login expirada. Faca login novamente com e-mail e senha.",
        ) from exc

    user_id = str(pre["sub"])
    email = str(pre["email"]).strip().lower()
    ident_2fa = f"2fa:{email}"
    controle_brute_force.verificar_bloqueio(ip, ident_2fa)

    sb = get_supabase()
    admin_user = sb.auth.admin.get_user_by_id(user_id).user
    app_meta = dict(getattr(admin_user, "app_metadata", None) or {})
    em_setup = bool(pre.get("setup"))
    segredo = app_meta.get("totp_pending_secret") if em_setup else app_meta.get("totp_secret")

    if not segredo or not verificar_codigo_totp(segredo, body.codigo):
        bloqueou, restantes = controle_brute_force.registrar_falha(ip, ident_2fa)
        if bloqueou:
            mins = max(1, settings.login_bloqueio_segundos // 60)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Codigo 2FA incorreto varias vezes. Bloqueado por {mins} minutos.",
                headers={"Retry-After": str(settings.login_bloqueio_segundos)},
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Codigo 2FA invalido. Tentativas restantes antes do bloqueio de 5 min: {restantes}.",
        )

    controle_brute_force.limpar_falhas(ip, ident_2fa)
    if em_setup:
        app_meta["totp_secret"] = segredo
        app_meta["totp_enabled"] = True
        app_meta.pop("totp_pending_secret", None)
        app_meta["totp_configurado_em"] = datetime.now(timezone.utc).isoformat()
        sb.auth.admin.update_user_by_id(user_id, {"app_metadata": app_meta})

    access_token = gerar_token_assinado(
        {
            "typ": "session",
            "sub": user_id,
            "email": email,
            "mfa": True,
        },
        ttl_segundos=settings.sessao_ttl_segundos,
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": settings.sessao_ttl_segundos,
        "user": {"id": user_id, "email": email, "mfa": True},
    }


@app.post("/api/auth/logout")
def auth_logout(
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    registro_revogacao.revogar_token(usuario.get("jti", ""), int(usuario.get("exp") or 0))
    return {"ok": True}


@app.get("/api/me")
def me(usuario: dict[str, Any] = Depends(exigir_usuario_autenticado)) -> dict[str, Any]:
    sb = get_supabase()
    super_admin = _eh_super_admin(usuario)
    organizacoes = []

    if super_admin:
        todas = (
            sb.table("organizacoes")
            .select("id, nome, slug, plano, modulos_ativos, ativo")
            .order("criado_em", desc=True)
            .execute()
        )
        for org in todas.data or []:
            if org.get("ativo"):
                organizacoes.append({**org, "papel": "gerente"})
    else:
        membros = (
            sb.table("membros_organizacao")
            .select("papel, organizacoes(id, nome, slug, plano, modulos_ativos, ativo)")
            .eq("user_id", usuario["id"])
            .execute()
        )
        for item in membros.data or []:
            org = item.get("organizacoes")
            if org and org.get("ativo"):
                organizacoes.append({**org, "papel": item.get("papel")})

    return {
        "usuario": usuario,
        "super_admin": super_admin,
        "papel_global": "gerente" if super_admin else "usuario",
        "organizacoes": organizacoes,
    }


@app.post("/api/organizacoes/inicial", status_code=status.HTTP_201_CREATED)
def criar_organizacao_inicial(
    body: CriarOrgRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    base_slug = re.sub(r"[^a-z0-9]+", "-", body.nome.lower()).strip("-") or "org"
    slug = f"{base_slug}-{datetime.now(timezone.utc).strftime('%H%M%S')}"
    modulos = [m for m in body.modulos_ativos if m in ("rastreador", "influenciadoras")]
    if not modulos:
        modulos = ["rastreador"]

    criada = (
        sb.table("organizacoes")
        .insert(
            {
                "nome": body.nome.strip(),
                "slug": slug,
                "plano": body.plano,
                "modulos_ativos": modulos,
            }
        )
        .execute()
    )
    org = (criada.data or [None])[0]
    if not org:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Nao foi possivel criar a organizacao.",
        )

    sb.table("membros_organizacao").insert(
        {"org_id": org["id"], "user_id": usuario["id"], "papel": "dono"}
    ).execute()

    return {"organizacao": {**org, "papel": "dono"}}


@app.get("/api/admin/organizacoes")
def admin_listar_organizacoes(
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    orgs = (
        sb.table("organizacoes")
        .select("id, nome, slug, plano, modulos_ativos, ativo, criado_em")
        .order("criado_em", desc=True)
        .execute()
    )
    return {"organizacoes": orgs.data or []}


@app.patch("/api/admin/organizacoes/{org_id}")
def admin_atualizar_organizacao(
    org_id: str,
    body: AdminAtualizarOrgRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    patch: dict[str, Any] = {}
    if body.ativo is not None:
        patch["ativo"] = body.ativo
    if body.plano is not None:
        patch["plano"] = body.plano
    if body.modulos_ativos is not None:
        patch["modulos_ativos"] = [
            m for m in body.modulos_ativos if m in ("rastreador", "influenciadoras")
        ]
    if not patch:
        return {"ok": True}
    res = sb.table("organizacoes").update(patch).eq("id", org_id).execute()
    return {"organizacao": (res.data or [{}])[0]}


@app.post("/api/admin/usuarios", status_code=status.HTTP_201_CREATED)
def admin_criar_usuario(
    body: AdminCriarUsuarioRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    email = body.email.strip().lower()
    try:
        criado = sb.auth.admin.create_user(
            {
                "email": email,
                "password": body.senha,
                "email_confirm": True,
            }
        )
        novo_id = criado.user.id
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Nao foi possivel criar usuario: {exc}",
        ) from exc

    sb.table("membros_organizacao").upsert(
        {"org_id": body.org_id, "user_id": novo_id, "papel": body.papel},
        on_conflict="org_id,user_id",
    ).execute()
    return {"usuario_id": novo_id, "email": email, "org_id": body.org_id, "papel": body.papel}


@app.get("/api/admin/usuarios")
def admin_listar_usuarios(
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    users = sb.auth.admin.list_users()
    lista = []
    for u in users or []:
        meta = getattr(u, "app_metadata", None) or {}
        lista.append(
            {
                "id": u.id,
                "email": u.email,
                "totp_enabled": bool(meta.get("totp_enabled") and meta.get("totp_secret")),
                "criado_em": str(getattr(u, "created_at", "") or ""),
            }
        )
    lista.sort(key=lambda item: (item.get("email") or "").lower())
    return {"usuarios": lista}


@app.post("/api/admin/usuarios/{user_id}/resetar-2fa")
def admin_resetar_2fa_usuario(
    user_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    admin_user = sb.auth.admin.get_user_by_id(user_id).user
    meta = dict(getattr(admin_user, "app_metadata", None) or {})
    meta["totp_enabled"] = False
    meta.pop("totp_secret", None)
    meta.pop("totp_pending_secret", None)
    sb.auth.admin.update_user_by_id(user_id, {"app_metadata": meta})
    registro_revogacao.revogar_usuario(user_id)
    return {"ok": True, "user_id": user_id}


@app.post("/api/tarefas", status_code=status.HTTP_201_CREATED)
def criar_tarefa(
    body: CriarTarefaRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    if body.org_id == "todas":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Selecione uma agencia especifica no menu para disparar uma tarefa.",
        )
    membro = _garantir_membro(sb, body.org_id, usuario)
    org = membro.get("organizacoes") or {}
    if not org.get("ativo") or body.modulo not in (org.get("modulos_ativos") or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Modulo '{body.modulo}' nao esta ativo no plano desta organizacao.",
        )

    inserido = (
        sb.table("fila_tarefas")
        .insert(
            {
                "org_id": body.org_id,
                "criado_por": usuario["id"],
                "modulo": body.modulo,
                "tipo_tarefa": body.tipo_tarefa,
                "parametros": body.parametros,
                "status": "pendente",
            }
        )
        .execute()
    )
    return {"tarefa": (inserido.data or [{}])[0]}


@app.get("/api/tarefas/{org_id}")
def listar_tarefas(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)

    q_tarefas = sb.table("fila_tarefas").select("*")
    if org_id != "todas":
        q_tarefas = q_tarefas.eq("org_id", org_id)
    tarefas = q_tarefas.order("criado_em", desc=True).limit(50).execute()
    workers = (
        sb.table("workers_status")
        .select("*")
        .not_.like("worker_id", "config-convite-%")
        .order("ultimo_ping", desc=True)
        .limit(10)
        .execute()
    )
    return {"tarefas": tarefas.data or [], "workers": workers.data or []}


@app.post("/api/tarefas/{org_id}/{tarefa_id}/cancelar")
def cancelar_tarefa(
    org_id: str,
    tarefa_id: int,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    q = sb.table("fila_tarefas").update(
        {
            "status": "cancelada",
            "log_resumo": "Cancelada pelo usuario.",
            "finalizado_em": datetime.now(timezone.utc).isoformat(),
        }
    ).eq("id", tarefa_id).in_("status", ["pendente", "em_execucao"])
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.execute()
    return {"tarefa": (res.data or [{}])[0]}


@app.get("/api/perfis/{org_id}")
def listar_perfis(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    q = sb.table("perfis_monitorados").select("*")
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.order("username", desc=False).limit(500).execute()
    return {"perfis": res.data or []}


@app.patch("/api/perfis/{org_id}/{perfil_id}")
def atualizar_perfil(
    org_id: str,
    perfil_id: int,
    body: AtualizarPerfilRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    patch: dict[str, Any] = {}
    if body.monitorar is not None:
        patch["monitorar"] = body.monitorar
    if body.username is not None:
        patch["username"] = sanitizar_username_ig(body.username)
    if body.nome_marca is not None:
        patch["nome_marca"] = body.nome_marca.strip() or None
    if body.tipo is not None:
        patch["tipo"] = body.tipo
    if not patch:
        return {"perfil": {}}
    q = sb.table("perfis_monitorados").update(patch).eq("id", perfil_id)
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.execute()
    return {"perfil": (res.data or [{}])[0]}


@app.delete("/api/perfis/{org_id}/{perfil_id}")
def remover_perfil(
    org_id: str,
    perfil_id: int,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    q = sb.table("perfis_monitorados").delete().eq("id", perfil_id)
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    q.execute()
    return {"ok": True, "id": perfil_id}


@app.post("/api/perfis/{org_id}", status_code=status.HTTP_201_CREATED)
def adicionar_perfil(
    org_id: str,
    body: CriarPerfilRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    if org_id == "todas":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Selecione uma agencia especifica no menu para adicionar perfil.",
        )
    _garantir_membro(sb, org_id, usuario)
    username = sanitizar_username_ig(body.username)
    res = (
        sb.table("perfis_monitorados")
        .upsert(
            {
                "org_id": org_id,
                "username": username,
                "nome_marca": (body.nome_marca or "").strip() or None,
                "tipo": body.tipo,
                "monitorar": True,
            },
            on_conflict="org_id,username",
        )
        .execute()
    )
    return {"perfil": (res.data or [{}])[0]}


@app.get("/api/influenciadoras/{org_id}")
def listar_influenciadoras(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    q = sb.table("influenciadoras").select("*")
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.order("nota_ia", desc=True, nullsfirst=False).limit(2000).execute()
    return {"influenciadoras": res.data or []}


_MAPA_STATUS_SHEET = {
    "sugerida": "Avaliar",
    "aprovada": "Convidar",
    "convidada": "Aguardando resposta",
    "descartada": "Descartar",
    "visitou": "Concluido",
}


def _sincronizar_linha_google_sheet(item: dict[str, Any]) -> bool:
    if not settings.gsheet_webapp_url or not item.get("username"):
        return False
    status_sheet = _MAPA_STATUS_SHEET.get(item.get("status") or "", "Avaliar")
    hoje_br = datetime.now(timezone.utc).strftime("%d/%m/%Y")
    payload_item = {
        "Status": status_sheet,
        "Motivo do descarte": item.get("motivo_descarte") or "",
        "Perfil": f"@{item['username']}",
        "Nome": item.get("nome") or "",
        "Link": f"https://instagram.com/{item['username']}",
        "Seguidores": item.get("seguidores") or "",
        "Views medianas dos Reels": item.get("mediana_views") or "",
        "Nota (0 a 100)": item.get("nota_ia") if item.get("nota_ia") is not None else "",
        "Por que escolhi": item.get("justificativa_ia") or "",
        "Convite pronto": item.get("convite_sugerido") or "",
        "Data do convite": hoje_br if item.get("status") == "convidada" else "",
    }
    try:
        resp = httpx.post(
            settings.gsheet_webapp_url,
            json={
                "key": settings.gsheet_webapp_key,
                "atualizar_existente": True,
                "itens": [payload_item],
            },
            timeout=25.0,
            follow_redirects=True,
        )
        return resp.status_code == 200
    except Exception:
        return False


@app.get("/api/config/convite/{org_id}")
def obter_config_convite(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    return {"config": _ler_config_convite(sb, org_id)}


@app.put("/api/config/convite/{org_id}")
def salvar_config_convite(
    org_id: str,
    body: ConfigConviteRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    alvo = _resolver_org_real(sb, org_id)
    chave = f"config-convite-{alvo}"
    detalhes = {
        "mensagem_oficial": body.mensagem_oficial.strip(),
        "marca": body.marca.strip(),
        "oferta": body.oferta.strip(),
        "voucher": body.voucher.strip(),
        "whatsapp": body.whatsapp.strip(),
    }
    sb.table("workers_status").upsert(
        {
            "worker_id": chave,
            "org_id": alvo if alvo != "global" else None,
            "nome_maquina": "config-nuvem",
            "sistema_operacional": "cloud",
            "status": "pausado",
            "ultimo_ping": datetime.now(timezone.utc).isoformat(),
            "detalhes": detalhes,
        },
        on_conflict="worker_id",
    ).execute()
    return {"ok": True, "config": detalhes}


@app.get("/api/influenciadoras/{org_id}/por-username/{username}")
def obter_influenciadora_por_username(
    org_id: str,
    username: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    user = username.strip().lstrip("@").lower()
    q = sb.table("influenciadoras").select("*").eq("username", user)
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.limit(1).execute()
    item = (res.data or [None])[0]

    q_prox = (
        sb.table("influenciadoras")
        .select("username,nota_ia")
        .eq("status", "sugerida")
        .not_.is_("nota_ia", "null")
        .neq("username", user)
        .order("nota_ia", desc=True)
        .limit(1)
    )
    if org_id != "todas":
        q_prox = q_prox.eq("org_id", org_id)
    prox = (q_prox.execute().data or [None])[0]
    cfg_convite = _ler_config_convite(sb, org_id)
    return {
        "influenciadora": item,
        "proxima": prox,
        "mensagem_oficial": cfg_convite.get("mensagem_oficial") or MENSAGEM_CONVITE_PADRAO,
    }


@app.post("/api/influenciadoras/{org_id}/decidir-por-username")
def decidir_influenciadora_por_username(
    org_id: str,
    body: DecidirUsernameRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    user = sanitizar_username_ig(body.username)

    target_org = org_id
    if target_org == "todas":
        orgs = sb.table("organizacoes").select("id").eq("ativo", True).order("criado_em").limit(1).execute().data
        if not orgs:
            raise HTTPException(status_code=400, detail="Nenhuma organizacao ativa encontrada.")
        target_org = orgs[0]["id"]

    res = (
        sb.table("influenciadoras")
        .upsert(
            {
                "org_id": target_org,
                "username": user,
                "status": body.status,
                "motivo_descarte": body.motivo_descarte,
                "origem": "extensao",
                "atualizado_em": datetime.now(timezone.utc).isoformat(),
            },
            on_conflict="org_id,username",
        )
        .execute()
    )
    atualizado = (res.data or [{}])[0]
    sincronizado_sheet = _sincronizar_linha_google_sheet(atualizado) if atualizado else False
    return {"influenciadora": atualizado, "google_sheets_atualizado": sincronizado_sheet}


@app.patch("/api/influenciadoras/{org_id}/{item_id}")
def atualizar_influenciadora(
    org_id: str,
    item_id: int,
    body: AtualizarInfluenciadoraRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario)
    q = sb.table("influenciadoras").update(
        {
            "status": body.status,
            "motivo_descarte": body.motivo_descarte,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        }
    ).eq("id", item_id)
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.execute()
    atualizado = (res.data or [{}])[0]
    sincronizado_sheet = _sincronizar_linha_google_sheet(atualizado) if atualizado else False
    return {"influenciadora": atualizado, "google_sheets_atualizado": sincronizado_sheet}


# =============================================================================
# ROTAS EXCLUSIVAS DO WORKER DE COLETA (autenticadas via X-Worker-Token)
# =============================================================================


@app.post("/api/worker/heartbeat")
def worker_heartbeat(
    body: WorkerHeartbeatRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    payload = {
        "worker_id": body.worker_id,
        "org_id": body.org_id,
        "nome_maquina": body.nome_maquina,
        "sistema_operacional": body.sistema_operacional,
        "status": body.status,
        "ultimo_ping": datetime.now(timezone.utc).isoformat(),
        "detalhes": body.detalhes,
    }
    sb.table("workers_status").upsert(payload, on_conflict="worker_id").execute()
    return {"ok": True}


@app.post("/api/worker/proxima-tarefa")
def worker_proxima_tarefa(
    worker_id: str,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    pendentes = (
        sb.table("fila_tarefas")
        .select("*")
        .eq("status", "pendente")
        .order("criado_em", desc=False)
        .limit(1)
        .execute()
    )
    if not pendentes.data:
        return {"tarefa": None}

    tarefa = pendentes.data[0]
    atualizada = (
        sb.table("fila_tarefas")
        .update(
            {
                "status": "em_execucao",
                "worker_id": worker_id,
                "iniciado_em": datetime.now(timezone.utc).isoformat(),
                "progresso": 5,
            }
        )
        .eq("id", tarefa["id"])
        .eq("status", "pendente")
        .execute()
    )
    if not atualizada.data:
        return {"tarefa": None}
    return {"tarefa": atualizada.data[0]}


@app.post("/api/worker/tarefas/{tarefa_id}/progresso")
def worker_progresso_tarefa(
    tarefa_id: int,
    body: WorkerProgressoRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    atual = (
        sb.table("fila_tarefas")
        .select("status")
        .eq("id", tarefa_id)
        .limit(1)
        .execute()
    )
    if atual.data and atual.data[0].get("status") == "cancelada":
        return {"ok": True, "cancelar": True}

    sb.table("fila_tarefas").update(
        {
            "progresso": body.progresso,
            "log_resumo": body.log_resumo,
            "resultado": body.resultado,
        }
    ).eq("id", tarefa_id).eq("status", "em_execucao").execute()
    return {"ok": True, "cancelar": False}


@app.post("/api/worker/tarefas/{tarefa_id}/concluir")
def worker_concluir_tarefa(
    tarefa_id: int,
    body: WorkerConcluirRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    atualizada = (
        sb.table("fila_tarefas")
        .update(
            {
                "status": body.status,
                "progresso": body.progresso,
                "log_resumo": body.log_resumo,
                "resultado": body.resultado,
                "finalizado_em": datetime.now(timezone.utc).isoformat(),
            }
        )
        .eq("id", tarefa_id)
        .execute()
    )
    return {"tarefa": (atualizada.data or [{}])[0]}


@app.get("/api/worker/influenciadoras-estado")
def worker_obter_estado_influenciadoras(
    org_id: str | None = None,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    alvo = _resolver_org_real(sb, org_id or "todas")
    q = sb.table("influenciadoras").select(
        "id,org_id,username,nome,seguidores,mediana_views,nota_ia,justificativa_ia,convite_sugerido,status,motivo_descarte,origem,atualizado_em"
    )
    if alvo and alvo != "global":
        q = q.eq("org_id", alvo)
    res = q.order("atualizado_em", desc=True).limit(2000).execute()
    return {"org_id": alvo, "itens": res.data or []}


@app.post("/api/worker/resultados/influenciadoras")
def worker_enviar_influenciadoras(
    body: WorkerLoteInfluenciadorasRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    if not body.itens:
        return {"salvos": 0}
    alvo_org = _resolver_org_real(sb, body.org_id)

    # Busca status atuais para nunca rebaixar decisao humana (aprovada/convidada/descartada/visitou) para sugerida
    users = [item.username.strip().lstrip("@").lower() for item in body.itens if item.username]
    existentes_map: dict[str, str] = {}
    for i in range(0, len(users), 100):
        bloco = users[i : i + 100]
        ex = (
            sb.table("influenciadoras")
            .select("username,status")
            .eq("org_id", alvo_org)
            .in_("username", bloco)
            .execute()
            .data
            or []
        )
        for row in ex:
            existentes_map[row["username"]] = row["status"]

    registros = []
    agora = datetime.now(timezone.utc).isoformat()
    for item in body.itens:
        u = item.username.strip().lstrip("@").lower()
        if not u:
            continue
        status_atual = existentes_map.get(u)
        status_novo = item.status
        if status_atual in ("aprovada", "convidada", "descartada", "visitou") and (
            not status_novo or status_novo == "sugerida"
        ):
            status_final = status_atual
        else:
            status_final = status_novo or status_atual or "sugerida"

        reg: dict[str, Any] = {
            "org_id": alvo_org,
            "username": u,
            "status": status_final,
            "origem": item.origem,
            "atualizado_em": agora,
        }
        if item.nome is not None:
            reg["nome"] = item.nome
        if item.seguidores is not None:
            reg["seguidores"] = item.seguidores
        if item.mediana_views is not None:
            reg["mediana_views"] = item.mediana_views
        if item.nota_ia is not None:
            reg["nota_ia"] = item.nota_ia
        if item.justificativa_ia is not None:
            reg["justificativa_ia"] = item.justificativa_ia
        if item.convite_sugerido is not None:
            reg["convite_sugerido"] = item.convite_sugerido
        if item.motivo_descarte is not None:
            reg["motivo_descarte"] = item.motivo_descarte
        registros.append(reg)

    for i in range(0, len(registros), 100):
        sb.table("influenciadoras").upsert(
            registros[i : i + 100], on_conflict="org_id,username"
        ).execute()
    return {"salvos": len(registros)}
