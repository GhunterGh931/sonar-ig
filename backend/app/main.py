from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import re
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .auth import (
    exigir_usuario_autenticado,
    exigir_worker_autenticado,
    get_supabase,
)
from .config import Settings, settings, validar_configuracao_producao
from .security import (
    USERNAME_IG_RE,
    autenticar_senha_supabase,
    cifrar_segredo,
    controle_brute_force,
    decifrar_segredo,
    eh_uuid_valido,
    extrair_ip_cliente,
    gerar_qr_code_data_uri,
    gerar_segredo_totp,
    gerar_token_assinado,
    limpar_totp_legado_app_metadata,
    neutralizar_formula_planilha,
    obter_estado_2fa_banco,
    registrar_log_acesso,
    registrar_sessao_banco,
    registro_revogacao,
    sanitizar_username_ig,
    validar_token_assinado,
    verificar_e_obter_passo_totp,
)

MAX_BODY_USUARIO_BYTES = 1 * 1024 * 1024  # 1 MB
MAX_BODY_WORKER_BYTES = 4 * 1024 * 1024   # 4 MB
MAX_FILA_PENDENTE_POR_ORG = 20

TIPOS_TAREFA_VALIDOS: dict[str, set[str]] = {
    "rastreador": {
        "rodada_completa",
        "rodada_fds",
        "teste_5_perfis",
        "carrossel_aprovados",
        "analisar_ajustes",
        "panorama_alunos",
    },
    "influenciadoras": {
        "busca_hibrida",
        "busca_personalizada",
        "avaliar_candidatas",
        "treinar_padrao",
        "treinar_planilha",
        "ensinar_referencias",
        "enviar_gsheet",
    },
}

TAREFAS_EXIGEM_ADMIN = {
    "carrossel_aprovados",
    "treinar_padrao",
    "treinar_planilha",
    "ensinar_referencias",
}


class _PayloadTooLargeError(Exception):
    pass


class _LimitePayloadESegurancaMiddleware:
    """
    Middleware ASGI puro que intercepta bytes reais de streaming/chunked (sem depender de Content-Length)
    e injeta cabecalhos de seguranca em todas as respostas HTTP.
    """

    def __init__(self, app_asgi: Any) -> None:
        self.app = app_asgi

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        limite = (
            MAX_BODY_WORKER_BYTES
            if path.startswith("/api/worker/")
            else MAX_BODY_USUARIO_BYTES
        )

        for k, v in scope.get("headers") or []:
            if k.lower() == b"content-length":
                try:
                    if int(v.decode("ascii")) > limite:
                        if settings.supabase_configurado:
                            registrar_log_acesso(
                                get_supabase(),
                                Request(scope),
                                evento="payload_excedido_413",
                                sucesso=False,
                                status_http=413,
                                motivo="Content-Length acima do limite permitido.",
                            )
                        resp = JSONResponse(
                            status_code=413,
                            content={"detail": "Payload excede o limite maximo permitido."},
                        )
                        await resp(scope, receive, send)
                        return
                except ValueError:
                    resp = JSONResponse(
                        status_code=400,
                        content={"detail": "Cabecalho Content-Length invalido."},
                    )
                    await resp(scope, receive, send)
                    return

        bytes_recebidos = 0
        status_resposta = 200

        async def receive_com_limite() -> dict[str, Any]:
            nonlocal bytes_recebidos
            mensagem = await receive()
            if mensagem.get("type") == "http.request":
                corpo = mensagem.get("body", b"") or b""
                bytes_recebidos += len(corpo)
                if bytes_recebidos > limite:
                    raise HTTPException(
                        status_code=413,
                        detail="Payload excede o limite maximo permitido.",
                    )
            return mensagem

        async def send_com_headers(mensagem: dict[str, Any]) -> None:
            nonlocal status_resposta
            if mensagem.get("type") == "http.response.start":
                status_resposta = int(mensagem.get("status") or 200)
                hdrs = list(mensagem.get("headers") or [])
                nomes = {h[0].lower() for h in hdrs}
                extras = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                ]
                if path.startswith("/api/auth"):
                    extras.append((b"cache-control", b"no-store"))
                for ek, ev in extras:
                    if ek not in nomes:
                        hdrs.append((ek, ev))
                mensagem = {**mensagem, "headers": hdrs}
            await send(mensagem)

        try:
            await self.app(scope, receive_com_limite, send_com_headers)
        except _PayloadTooLargeError:
            status_resposta = 413
            resp = JSONResponse(
                status_code=413,
                content={"detail": "Payload excede o limite maximo permitido."},
            )
            await resp(scope, receive, send_com_headers)

        # Registra automaticamente tentativas barradas (401/403/404/413/422/429) ainda nao auditadas na rota
        ja_auditado = bool((scope.get("state") or {}).get("auditoria_registrada"))
        if (
            not ja_auditado
            and status_resposta in (401, 403, 404, 413, 422, 429)
            and path != "/favicon.ico"
            and scope.get("method") != "OPTIONS"
        ):
            try:
                sb_log = get_supabase()
                mapa_ev = {
                    401: "acesso_negado_401",
                    403: "acesso_proibido_403",
                    404: "sondagem_rota_404",
                    413: "payload_excedido_413",
                    422: "entrada_invalida_422",
                    429: "bloqueio_limite_429",
                }
                registrar_log_acesso(
                    sb_log,
                    Request(scope),
                    evento=mapa_ev.get(status_resposta, f"erro_http_{status_resposta}"),
                    sucesso=False,
                    status_http=status_resposta,
                    motivo=f"Requisicao barrada com HTTP {status_resposta}.",
                )
            except Exception:
                pass


def criar_app(cfg: Settings = settings) -> FastAPI:
    validar_configuracao_producao(cfg)
    em_producao = (cfg.app_env or "").strip().lower() == "production"

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        validar_configuracao_producao(cfg)
        yield

    application = FastAPI(
        title=cfg.app_name,
        version="0.5.0",
        docs_url=None if em_producao else "/docs",
        redoc_url=None,
        openapi_url=None if em_producao else "/openapi.json",
        lifespan=lifespan,
    )

    origens = list(cfg.cors_origins)
    if cfg.chrome_extension_id:
        origens.append(f"chrome-extension://{cfg.chrome_extension_id}")

    application.add_middleware(_LimitePayloadESegurancaMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origens,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Worker-Token"],
    )

    application.include_router(router)
    return application


router = APIRouter()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TelemetriaClienteRequest(StrictModel):
    fuso_horario: str | None = Field(default=None, max_length=80)
    tela: str | None = Field(default=None, max_length=40)
    viewport: str | None = Field(default=None, max_length=40)
    idioma: str | None = Field(default=None, max_length=40)
    idiomas: list[str] | None = Field(default=None, max_length=10)
    plataforma: str | None = Field(default=None, max_length=60)
    nucleos_cpu: int | None = Field(default=None, ge=0, le=512)
    memoria_gb: float | None = Field(default=None, ge=0, le=2048)
    touch_points: int | None = Field(default=None, ge=0, le=64)


class LoginRequest(StrictModel):
    email: str = Field(min_length=5, max_length=120)
    senha: str = Field(min_length=6, max_length=128)
    telemetria: TelemetriaClienteRequest | None = None


class Verificar2FARequest(StrictModel):
    pre_auth_token: str = Field(min_length=10, max_length=2000)
    codigo: str = Field(min_length=6, max_length=12)
    telemetria: TelemetriaClienteRequest | None = None


class CriarOrgRequest(StrictModel):
    nome: str = Field(min_length=2, max_length=80)
    plano: str = Field(default="interno", pattern="^(interno|starter|pro|agencia)$")
    modulos_ativos: list[str] = Field(
        default_factory=lambda: ["rastreador", "influenciadoras"], max_length=5
    )


class AdminCriarUsuarioRequest(StrictModel):
    email: str = Field(min_length=5, max_length=120)
    senha: str = Field(min_length=12, max_length=128)
    org_id: str = Field(min_length=2, max_length=64)
    papel: str = Field(default="membro", pattern="^(dono|admin|membro)$")


class AdminAtualizarOrgRequest(StrictModel):
    ativo: bool | None = None
    plano: str | None = Field(default=None, pattern="^(interno|starter|pro|agencia)$")
    modulos_ativos: list[str] | None = Field(default=None, max_length=5)


def _validar_linhas_sem_flag(texto: str, nome_campo: str) -> None:
    for parte in re.split(r"[\r\n,]+", texto):
        item = parte.strip()
        if not item:
            continue
        if item.startswith("-"):
            raise ValueError(f"Valor invalido em '{nome_campo}': opcoes iniciadas por '-' nao sao permitidas.")


class CriarTarefaRequest(StrictModel):
    org_id: str = Field(min_length=2, max_length=64)
    modulo: str = Field(pattern="^(rastreador|influenciadoras)$")
    tipo_tarefa: str = Field(min_length=2, max_length=80)
    parametros: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validar_tipo_e_parametros(self) -> "CriarTarefaRequest":
        permitidos = TIPOS_TAREFA_VALIDOS.get(self.modulo, set())
        if self.tipo_tarefa not in permitidos:
            raise ValueError(f"Tipo de tarefa '{self.tipo_tarefa}' nao permitido para '{self.modulo}'.")

        raw = json.dumps(self.parametros, ensure_ascii=False)
        if len(raw.encode("utf-8")) > 16_384:
            raise ValueError("Parametros da tarefa excedem o limite de 16 KB.")

        p = self.parametros
        if "modo" in p and p["modo"] not in ("hibrido", "api", "navegador"):
            raise ValueError("Modo de busca invalido.")
        for campo_num in ("quantidade", "max_perfis"):
            if campo_num in p:
                val = p[campo_num]
                if isinstance(val, bool) or not isinstance(val, int) or not (1 <= val <= 50):
                    raise ValueError(f"Campo '{campo_num}' deve ser inteiro entre 1 e 50.")

        for campo_lista in ("boas", "ruins", "lista"):
            if campo_lista in p and p[campo_lista] is not None:
                s = str(p[campo_lista])
                if len(s) > 8_000:
                    raise ValueError(f"Campo '{campo_lista}' muito longo.")
                _validar_linhas_sem_flag(s, campo_lista)

        for campo_txt in ("obs", "melhoria"):
            if campo_txt in p and p[campo_txt] is not None:
                s = str(p[campo_txt]).strip()
                if len(s) > 500 or s.startswith("-"):
                    raise ValueError(f"Campo '{campo_txt}' invalido.")

        return self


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


def _config_convite_default() -> dict[str, Any]:
    return {
        "mensagem_oficial": MENSAGEM_CONVITE_PADRAO,
        "marca": "Cheirin Bão",
        "oferta": "nossa campanha de Natal, que vai dar um BYD 0KM de presente! 🎄🚗",
        "voucher": "R$ 150",
        "whatsapp": "(35) 99885-5589",
    }


def _ler_config_convite(sb: Any, org_id: str) -> dict[str, Any]:
    if org_id == "todas":
        orgs = (
            sb.table("organizacoes")
            .select("config_convite")
            .eq("ativo", True)
            .order("criado_em")
            .limit(1)
            .execute()
            .data
        )
    else:
        orgs = (
            sb.table("organizacoes")
            .select("config_convite")
            .eq("id", org_id)
            .limit(1)
            .execute()
            .data
        )
    if orgs and isinstance(orgs[0].get("config_convite"), dict):
        cfg = orgs[0]["config_convite"]
        if cfg.get("mensagem_oficial"):
            return cfg
    return _config_convite_default()


class AtualizarInfluenciadoraRequest(StrictModel):
    status: str = Field(pattern="^(sugerida|aprovada|descartada|convidada|visitou)$")
    motivo_descarte: str | None = Field(default=None, max_length=300)


class WorkerHeartbeatRequest(StrictModel):
    worker_id: str = Field(min_length=2, max_length=100)
    org_id: str | None = Field(default=None, max_length=64)
    nome_maquina: str = Field(min_length=1, max_length=120)
    sistema_operacional: str = Field(default="desconhecido", max_length=80)
    status: str = Field(default="online", pattern="^(online|ocupado|pausado|offline)$")
    detalhes: dict[str, Any] = Field(default_factory=dict)

    @field_validator("worker_id")
    @classmethod
    def _bloquear_prefixo_reservado(cls, v: str) -> str:
        limpo = v.strip()
        if limpo.lower().startswith("config-"):
            raise ValueError("Prefixo 'config-' reservado pelo sistema.")
        return limpo


class WorkerProgressoRequest(StrictModel):
    progresso: int = Field(default=10, ge=0, le=100)
    log_resumo: str = Field(default="", max_length=500)
    resultado: dict[str, Any] = Field(default_factory=dict)


class WorkerConcluirRequest(StrictModel):
    status: str = Field(pattern="^(concluida|erro)$")
    progresso: int = Field(default=100, ge=0, le=100)
    log_resumo: str = Field(default="", max_length=1000)
    resultado: dict[str, Any] = Field(default_factory=dict)
    worker_id: str | None = Field(default=None, max_length=100)


class WorkerInfluenciadoraItem(StrictModel):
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

    @field_validator("username")
    @classmethod
    def _validar_username_estrito(cls, v: str) -> str:
        limpo = (v or "").strip().lstrip("@").strip("/").lower()
        if not USERNAME_IG_RE.match(limpo):
            raise ValueError("Username invalido no lote do worker.")
        return limpo


class WorkerLoteInfluenciadorasRequest(StrictModel):
    org_id: str = Field(min_length=2, max_length=64)
    lido_em: str | None = Field(default=None, max_length=64)
    itens: list[WorkerInfluenciadoraItem] = Field(default_factory=list, max_length=500)


def _eh_super_admin(usuario: dict[str, Any]) -> bool:
    uid = (usuario.get("id") or "").strip().lower()
    if uid and uid in settings.super_admin_user_ids:
        return True
    email = (usuario.get("email") or "").strip().lower()
    return bool(email and email in settings.super_admin_emails)


def _exigir_super_admin(usuario: dict[str, Any]) -> None:
    if not _eh_super_admin(usuario):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito ao administrador da plataforma.",
        )


def _exigir_papel(membro: dict[str, Any], papeis_permitidos: set[str]) -> None:
    papel = str(membro.get("papel") or "").lower()
    if papel not in papeis_permitidos and papel != "gerente":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Seu papel nesta agencia nao permite executar esta operacao.",
        )


def _garantir_membro(
    sb: Any,
    org_id: str,
    usuario: dict[str, Any],
    *,
    modulo_exigido: str | None = None,
    escrita: bool = False,
) -> dict[str, Any]:
    eh_gerente = _eh_super_admin(usuario)

    if org_id == "todas":
        if not eh_gerente:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Sem permissao para visualizar todas as organizacoes.",
            )
        if escrita:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Selecione uma agencia especifica para gravar alteracoes.",
            )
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

    if not eh_uuid_valido(org_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Identificador de organizacao invalido.",
        )

    if eh_gerente:
        org_res = (
            sb.table("organizacoes")
            .select("*")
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
        vinculo = {"org_id": org_id, "papel": "gerente", "organizacoes": org}
    else:
        membro_res = (
            sb.table("membros_organizacao")
            .select("org_id, papel, organizacoes(*)")
            .eq("org_id", org_id)
            .eq("user_id", usuario["id"])
            .limit(1)
            .execute()
        )
        if not membro_res.data:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Sem permissao nesta organizacao.",
            )
        vinculo = membro_res.data[0]
        org = vinculo.get("organizacoes") or {}

    if not org or not org.get("ativo"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Esta agencia esta bloqueada ou inativa.",
        )
    if modulo_exigido and modulo_exigido not in (org.get("modulos_ativos") or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Modulo '{modulo_exigido}' nao esta ativo nesta agencia.",
        )
    return vinculo


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "app": settings.app_name,
        "env": settings.app_env,
        "supabase_configurado": settings.supabase_configurado,
        "seguranca_2fa": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.post("/api/auth/login")
def auth_login(body: LoginRequest, request: Request) -> dict[str, Any]:
    ip = extrair_ip_cliente(request)
    email = body.email.strip().lower()
    telem = body.telemetria.model_dump(exclude_none=True) if body.telemetria else None

    try:
        slot = controle_brute_force.reservar_tentativa(ip, email)
    except HTTPException as exc:
        try:
            registrar_log_acesso(
                get_supabase(),
                request,
                evento="login_bloqueado_429",
                sucesso=False,
                status_http=429,
                email_tentado=email,
                motivo=str(exc.detail),
                telemetria_cliente=telem,
            )
        except Exception:
            pass
        raise

    try:
        user = autenticar_senha_supabase(email, body.senha)
    except HTTPException:
        controle_brute_force.confirmar_sucesso(ip, email, slot)
        raise

    if not user:
        bloqueou, restantes = controle_brute_force.confirmar_falha(ip, email)
        if bloqueou:
            mins = max(1, settings.login_bloqueio_segundos // 60)
            det = f"Muitas tentativas de senha incorreta. Acesso bloqueado por {mins} minutos."
            try:
                registrar_log_acesso(
                    get_supabase(),
                    request,
                    evento="login_bloqueado_429",
                    sucesso=False,
                    status_http=429,
                    email_tentado=email,
                    motivo=det,
                    telemetria_cliente=telem,
                )
            except Exception:
                pass
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=det,
                headers={"Retry-After": str(settings.login_bloqueio_segundos)},
            )
        try:
            registrar_log_acesso(
                get_supabase(),
                request,
                evento="login_senha_falha",
                sucesso=False,
                status_http=401,
                email_tentado=email,
                motivo=f"Senha ou e-mail invalido (restam {restantes} tentativas).",
                telemetria_cliente=telem,
            )
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"E-mail ou senha invalidos. Tentativas restantes antes do bloqueio de 5 min: {restantes}.",
        )

    controle_brute_force.confirmar_sucesso(ip, email, slot)
    sb = get_supabase()
    limpar_totp_legado_app_metadata(sb, user["id"], user.get("app_metadata"))

    est_2fa = obter_estado_2fa_banco(sb, user["id"])
    totp_enabled = bool(est_2fa.get("totp_enabled") and est_2fa.get("totp_secret_enc"))
    versao_sessao = int(est_2fa.get("sessao_versao") or 1)

    registrar_log_acesso(
        sb,
        request,
        evento="login_senha_ok",
        sucesso=True,
        status_http=200,
        email_tentado=user["email"],
        user_id=user["id"],
        motivo="Senha validada; aguardando codigo 2FA.",
        telemetria_cliente=telem,
    )

    segredo_novo = gerar_segredo_totp() if not totp_enabled else None
    pre_auth_token = gerar_token_assinado(
        {
            "typ": "pre_auth",
            "sub": user["id"],
            "email": user["email"],
            "setup": not totp_enabled,
            "ver": versao_sessao,
        },
        ttl_segundos=300,
    )
    pre_payload = validar_token_assinado(pre_auth_token, tipo_esperado="pre_auth")
    registrar_sessao_banco(
        sb,
        jti=str(pre_payload["jti"]),
        user_id=user["id"],
        tipo="pre_auth",
        ttl_segundos=300,
        sessao_versao=versao_sessao,
        totp_pending_plain=segredo_novo,
    )

    if not totp_enabled and segredo_novo:
        qr_data_uri = gerar_qr_code_data_uri(user["email"], segredo_novo, issuer=settings.app_name)
        return {
            "requires_2fa": True,
            "requires_2fa_setup": True,
            "pre_auth_token": pre_auth_token,
            "email": user["email"],
            "qr_code_data_uri": qr_data_uri,
            "chave_manual": segredo_novo,
        }

    return {
        "requires_2fa": True,
        "requires_2fa_setup": False,
        "pre_auth_token": pre_auth_token,
        "email": user["email"],
    }


@router.post("/api/auth/2fa/verificar")
def auth_verificar_2fa(body: Verificar2FARequest, request: Request) -> dict[str, Any]:
    ip = extrair_ip_cliente(request)
    telem = body.telemetria.model_dump(exclude_none=True) if body.telemetria else None
    try:
        pre = validar_token_assinado(body.pre_auth_token, tipo_esperado="pre_auth")
    except Exception as exc:
        try:
            registrar_log_acesso(
                get_supabase(),
                request,
                evento="2fa_preauth_invalido",
                sucesso=False,
                status_http=401,
                motivo="Token pre_auth invalido ou expirado.",
                telemetria_cliente=telem,
            )
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Etapa de login expirada. Faca login novamente com e-mail e senha.",
        ) from exc

    user_id = str(pre["sub"])
    email = str(pre["email"]).strip().lower()
    pre_jti = str(pre["jti"])
    ident_2fa = f"2fa:{email}"
    try:
        slot = controle_brute_force.reservar_tentativa(ip, ident_2fa)
    except HTTPException as exc:
        try:
            registrar_log_acesso(
                get_supabase(),
                request,
                evento="2fa_bloqueado_429",
                sucesso=False,
                status_http=429,
                email_tentado=email,
                user_id=user_id,
                motivo=str(exc.detail),
                telemetria_cliente=telem,
            )
        except Exception:
            pass
        raise

    sb = get_supabase()
    pre_res = (
        sb.table("seguranca_sessoes")
        .select("jti, user_id, revogado, expira_em, totp_pending_enc, sessao_versao")
        .eq("jti", pre_jti)
        .eq("tipo", "pre_auth")
        .limit(1)
        .execute()
    )
    pre_sess = (pre_res.data or [None])[0]
    if not pre_sess or pre_sess.get("revogado") or str(pre_sess.get("user_id")) != user_id:
        controle_brute_force.confirmar_sucesso(ip, ident_2fa, slot)
        registrar_log_acesso(
            sb,
            request,
            evento="2fa_preauth_reutilizado",
            sucesso=False,
            status_http=401,
            email_tentado=email,
            user_id=user_id,
            motivo="Tentativa de reutilizar pre_auth_token.",
            telemetria_cliente=telem,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de pre-autenticacao ja utilizado ou invalido.",
        )

    est_2fa = obter_estado_2fa_banco(sb, user_id)
    versao_atual = int(est_2fa.get("sessao_versao") or 1)
    em_setup = bool(pre.get("setup"))

    if em_setup:
        if est_2fa.get("totp_enabled") and est_2fa.get("totp_secret_enc"):
            controle_brute_force.confirmar_sucesso(ip, ident_2fa, slot)
            registrar_log_acesso(
                sb,
                request,
                evento="2fa_setup_concorrente_recusado",
                sucesso=False,
                status_http=401,
                email_tentado=email,
                user_id=user_id,
                motivo="Tentativa de ativar QR antigo apos 2FA ja ativo.",
                telemetria_cliente=telem,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="O 2FA ja foi ativado para esta conta. Faca um novo login.",
            )
        segredo = decifrar_segredo(pre_sess.get("totp_pending_enc"))
        ultimo_passo = int(est_2fa.get("ultimo_passo_totp") or 0) or None
    else:
        segredo = decifrar_segredo(est_2fa.get("totp_secret_enc"))
        ultimo_passo = int(est_2fa.get("ultimo_passo_totp") or 0) or None

    ok_totp, passo_usado = verificar_e_obter_passo_totp(
        segredo or "", body.codigo, ultimo_passo=ultimo_passo
    )
    if not segredo or not ok_totp:
        bloqueou, restantes = controle_brute_force.confirmar_falha(ip, ident_2fa)
        if bloqueou:
            mins = max(1, settings.login_bloqueio_segundos // 60)
            det = f"Codigo 2FA incorreto varias vezes. Bloqueado por {mins} minutos."
            registrar_log_acesso(
                sb,
                request,
                evento="2fa_bloqueado_429",
                sucesso=False,
                status_http=429,
                email_tentado=email,
                user_id=user_id,
                motivo=det,
                telemetria_cliente=telem,
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=det,
                headers={"Retry-After": str(settings.login_bloqueio_segundos)},
            )
        registrar_log_acesso(
            sb,
            request,
            evento="2fa_codigo_falha",
            sucesso=False,
            status_http=401,
            email_tentado=email,
            user_id=user_id,
            motivo=f"Codigo 2FA invalido ou repetido (restam {restantes}).",
            telemetria_cliente=telem,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Codigo 2FA invalido ou ja utilizado. Tentativas restantes: {restantes}.",
        )

    # Consumo atomico de uso unico do pre_auth_token (M5)
    consumo = (
        sb.table("seguranca_sessoes")
        .update({"revogado": True, "totp_pending_enc": None})
        .eq("jti", pre_jti)
        .eq("revogado", False)
        .execute()
    )
    if not consumo.data:
        controle_brute_force.confirmar_sucesso(ip, ident_2fa, slot)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token de pre-autenticacao ja utilizado.",
        )

    controle_brute_force.confirmar_sucesso(ip, ident_2fa, slot)
    registro_revogacao.revogar_token(pre_jti, int(pre.get("exp") or 0))

    sb.table("seguranca_2fa").upsert(
        {
            "user_id": user_id,
            "totp_secret_enc": cifrar_segredo(segredo),
            "totp_enabled": True,
            "ultimo_passo_totp": passo_usado,
            "sessao_versao": versao_atual,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        },
        on_conflict="user_id",
    ).execute()

    access_token = gerar_token_assinado(
        {
            "typ": "session",
            "sub": user_id,
            "email": email,
            "mfa": True,
            "ver": versao_atual,
        },
        ttl_segundos=settings.sessao_ttl_segundos,
    )
    sess_payload = validar_token_assinado(access_token, tipo_esperado="session")
    registrar_sessao_banco(
        sb,
        jti=str(sess_payload["jti"]),
        user_id=user_id,
        tipo="session",
        ttl_segundos=settings.sessao_ttl_segundos,
        sessao_versao=versao_atual,
    )
    registrar_log_acesso(
        sb,
        request,
        evento="login_2fa_sucesso",
        sucesso=True,
        status_http=200,
        email_tentado=email,
        user_id=user_id,
        motivo="Ativacao inicial de 2FA concluida." if em_setup else "Sessao autenticada com 2FA.",
        telemetria_cliente=telem,
        jti_sessao=str(sess_payload["jti"]),
    )

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": settings.sessao_ttl_segundos,
        "user": {"id": user_id, "email": email, "mfa": True},
    }


@router.post("/api/auth/logout")
def auth_logout(
    request: Request,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    jti = usuario.get("jti", "")
    if jti:
        sb.table("seguranca_sessoes").update({"revogado": True}).eq("jti", jti).execute()
    registro_revogacao.revogar_token(jti, int(usuario.get("exp") or 0))
    registrar_log_acesso(
        sb,
        request,
        evento="logout",
        sucesso=True,
        status_http=200,
        email_tentado=usuario.get("email"),
        user_id=usuario.get("id"),
        motivo="Logout manual realizado.",
    )
    return {"ok": True}


@router.get("/api/me")
def me(
    request: Request,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    registrar_log_acesso(
        sb,
        request,
        evento="sessao_ativa_painel",
        sucesso=True,
        status_http=200,
        email_tentado=usuario.get("email"),
        user_id=usuario.get("id"),
        motivo="Acesso autenticado ao painel.",
        jti_sessao=usuario.get("jti"),
    )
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
        "usuario": {"id": usuario["id"], "email": usuario["email"], "mfa": True},
        "super_admin": super_admin,
        "papel_global": "gerente" if super_admin else "usuario",
        "organizacoes": organizacoes,
    }


@router.post("/api/organizacoes/inicial", status_code=status.HTTP_201_CREATED)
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


@router.get("/api/admin/organizacoes")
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


@router.patch("/api/admin/organizacoes/{org_id}")
def admin_atualizar_organizacao(
    org_id: str,
    body: AdminAtualizarOrgRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    if not eh_uuid_valido(org_id):
        raise HTTPException(status_code=400, detail="org_id invalido.")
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


@router.post("/api/admin/usuarios", status_code=status.HTTP_201_CREATED)
def admin_criar_usuario(
    body: AdminCriarUsuarioRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    if not eh_uuid_valido(body.org_id):
        raise HTTPException(status_code=400, detail="Organizacao invalida.")
    sb = get_supabase()
    org_chk = sb.table("organizacoes").select("id").eq("id", body.org_id).limit(1).execute()
    if not org_chk.data:
        raise HTTPException(status_code=404, detail="Organizacao nao encontrada.")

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

    try:
        sb.table("membros_organizacao").upsert(
            {"org_id": body.org_id, "user_id": novo_id, "papel": body.papel},
            on_conflict="org_id,user_id",
        ).execute()
    except Exception as exc:
        try:
            sb.auth.admin.delete_user(novo_id)
        except Exception:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Falha ao vincular usuario a organizacao.",
        ) from exc

    return {"usuario_id": novo_id, "email": email, "org_id": body.org_id, "papel": body.papel}


@router.get("/api/admin/usuarios")
def admin_listar_usuarios(
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    estados_res = sb.table("seguranca_2fa").select("user_id, totp_enabled").execute()
    mapa_2fa = {
        str(r["user_id"]): bool(r.get("totp_enabled"))
        for r in (estados_res.data or [])
    }

    usuarios_acumulados = []
    pagina = 1
    while True:
        lote = sb.auth.admin.list_users(page=pagina, per_page=200)
        if not lote:
            break
        usuarios_acumulados.extend(lote)
        if len(lote) < 200:
            break
        pagina += 1

    lista = []
    for u in usuarios_acumulados:
        lista.append(
            {
                "id": u.id,
                "email": u.email,
                "totp_enabled": mapa_2fa.get(str(u.id), False),
                "criado_em": str(getattr(u, "created_at", "") or ""),
            }
        )
    lista.sort(key=lambda item: (item.get("email") or "").lower())
    return {"usuarios": lista}


@router.post("/api/admin/usuarios/{user_id}/resetar-2fa")
def admin_resetar_2fa_usuario(
    user_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    if not eh_uuid_valido(user_id):
        raise HTTPException(status_code=400, detail="user_id invalido.")
    sb = get_supabase()

    est = obter_estado_2fa_banco(sb, user_id)
    nova_versao = int(est.get("sessao_versao") or 1) + 1
    sb.table("seguranca_2fa").upsert(
        {
            "user_id": user_id,
            "totp_secret_enc": None,
            "totp_enabled": False,
            "sessao_versao": nova_versao,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        },
        on_conflict="user_id",
    ).execute()

    sb.table("seguranca_sessoes").update(
        {"revogado": True, "totp_pending_enc": None}
    ).eq("user_id", user_id).execute()
    limpar_totp_legado_app_metadata(sb, user_id)
    registro_revogacao.revogar_usuario(user_id, versao_minima=nova_versao)
    return {"ok": True, "user_id": user_id, "sessao_versao": nova_versao}


@router.get("/api/admin/logs-acesso")
def admin_listar_logs_acesso(
    limite: int = 150,
    apenas_falhas: bool = False,
    busca: str | None = None,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    _exigir_super_admin(usuario)
    sb = get_supabase()
    lim_seguro = max(1, min(300, int(limite)))
    q = sb.table("seguranca_logs_acesso").select("*")
    if apenas_falhas:
        q = q.eq("sucesso", False)
    res = q.order("criado_em", desc=True).limit(lim_seguro).execute()
    itens = res.data or []

    termo = (busca or "").strip().lower()
    if termo:
        itens = [
            it
            for it in itens
            if termo in str(it.get("ip") or "").lower()
            or termo in str(it.get("email_tentado") or "").lower()
            or termo in str(it.get("evento") or "").lower()
            or termo in str(it.get("rota") or "").lower()
            or termo in str(it.get("pais") or "").lower()
            or termo in str(it.get("user_agent") or "").lower()
        ]

    ips_unicos = len({it.get("ip") for it in itens if it.get("ip")})
    total_falhas = sum(1 for it in itens if not it.get("sucesso"))
    total_bots = sum(
        1
        for it in itens
        if isinstance(it.get("detalhes"), dict)
        and it["detalhes"].get("eh_automacao_ou_ferramenta")
    )
    return {
        "logs": itens,
        "resumo": {
            "exibidos": len(itens),
            "falhas": total_falhas,
            "ips_unicos": ips_unicos,
            "automacoes_ou_bots": total_bots,
        },
    }


@router.post("/api/tarefas", status_code=status.HTTP_201_CREATED)
def criar_tarefa(
    body: CriarTarefaRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    membro = _garantir_membro(
        sb,
        body.org_id,
        usuario,
        modulo_exigido=body.modulo,
        escrita=True,
    )
    if body.tipo_tarefa in TAREFAS_EXIGEM_ADMIN:
        _exigir_papel(membro, {"dono", "admin"})

    org = membro.get("organizacoes") or {}
    limite_dia = int(org.get("limite_buscas_dia") or 50)

    ativas = (
        sb.table("fila_tarefas")
        .select("id, status, criado_em")
        .eq("org_id", body.org_id)
        .execute()
        .data
        or []
    )
    pendentes = [t for t in ativas if t.get("status") in ("pendente", "em_execucao")]
    if len(pendentes) >= MAX_FILA_PENDENTE_POR_ORG:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Fila cheia: aguarde concluir as {len(pendentes)} tarefas em andamento.",
        )

    hoje_prefixo = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    criadas_hoje = [
        t for t in ativas if str(t.get("criado_em") or "").startswith(hoje_prefixo)
    ]
    if len(criadas_hoje) >= limite_dia:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Limite diario de {limite_dia} tarefas atingido para esta agencia.",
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


@router.get("/api/tarefas/{org_id}")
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

    q_workers = sb.table("workers_status").select(
        "worker_id, org_id, nome_maquina, status, ultimo_ping"
    )
    if org_id != "todas":
        q_workers = q_workers.eq("org_id", org_id)
    workers_raw = (
        q_workers.not_.like("worker_id", "config-%")
        .order("ultimo_ping", desc=True)
        .limit(10)
        .execute()
    )
    workers = [
        {
            "worker_id": w.get("worker_id"),
            "org_id": w.get("org_id"),
            "nome_maquina": w.get("nome_maquina"),
            "status": w.get("status"),
            "ultimo_ping": w.get("ultimo_ping"),
        }
        for w in (workers_raw.data or [])
    ]
    return {"tarefas": tarefas.data or [], "workers": workers}


@router.post("/api/tarefas/{org_id}/{tarefa_id}/cancelar")
def cancelar_tarefa(
    org_id: str,
    tarefa_id: int,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario, escrita=True)
    res = (
        sb.table("fila_tarefas")
        .update(
            {
                "status": "cancelada",
                "log_resumo": "Cancelada pelo usuario.",
                "finalizado_em": datetime.now(timezone.utc).isoformat(),
            }
        )
        .eq("id", tarefa_id)
        .eq("org_id", org_id)
        .in_("status", ["pendente", "em_execucao"])
        .execute()
    )
    return {"tarefa": (res.data or [{}])[0]}


@router.get("/api/perfis/{org_id}")
def listar_perfis(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario, modulo_exigido="rastreador")
    q = sb.table("perfis_monitorados").select("*")
    if org_id != "todas":
        q = q.eq("org_id", org_id)
    res = q.order("username", desc=False).limit(500).execute()
    return {"perfis": res.data or []}


@router.patch("/api/perfis/{org_id}/{perfil_id}")
def atualizar_perfil(
    org_id: str,
    perfil_id: int,
    body: AtualizarPerfilRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario, modulo_exigido="rastreador", escrita=True)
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
    res = (
        sb.table("perfis_monitorados")
        .update(patch)
        .eq("id", perfil_id)
        .eq("org_id", org_id)
        .execute()
    )
    return {"perfil": (res.data or [{}])[0]}


@router.delete("/api/perfis/{org_id}/{perfil_id}")
def remover_perfil(
    org_id: str,
    perfil_id: int,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    membro = _garantir_membro(
        sb, org_id, usuario, modulo_exigido="rastreador", escrita=True
    )
    _exigir_papel(membro, {"dono", "admin"})
    sb.table("perfis_monitorados").delete().eq("id", perfil_id).eq("org_id", org_id).execute()
    return {"ok": True, "id": perfil_id}


@router.post("/api/perfis/{org_id}", status_code=status.HTTP_201_CREATED)
def adicionar_perfil(
    org_id: str,
    body: CriarPerfilRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    membro = _garantir_membro(
        sb, org_id, usuario, modulo_exigido="rastreador", escrita=True
    )
    org = membro.get("organizacoes") or {}
    limite_perfis = int(org.get("limite_perfis") or 300)
    atuais = sb.table("perfis_monitorados").select("id").eq("org_id", org_id).execute().data or []
    if len(atuais) >= limite_perfis:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Limite de {limite_perfis} perfis monitorados atingido.",
        )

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


@router.get("/api/influenciadoras/{org_id}")
def listar_influenciadoras(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario, modulo_exigido="influenciadoras")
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


def _obter_destino_planilha_org(org: dict[str, Any]) -> tuple[str, str]:
    """
    Isola a Planilha Google por agencia (A6):
    1) Se a propria organizacao tem gsheet_webapp_url configurada, usa ela.
    2) Caso contrario, o fallback de ambiente so vale para a agencia dona dele
       (GSHEET_ORG_ID explicito ou plano 'interno' da agencia-interna).
    """
    url_org = (org.get("gsheet_webapp_url") or "").strip()
    key_org = decifrar_segredo(org.get("gsheet_webapp_key_enc")) or ""
    if url_org and key_org:
        return url_org, key_org

    if not settings.gsheet_webapp_url or not settings.gsheet_webapp_key:
        return "", ""

    org_id = str(org.get("id") or "")
    if settings.gsheet_org_id:
        if org_id == settings.gsheet_org_id:
            return settings.gsheet_webapp_url, settings.gsheet_webapp_key
        return "", ""

    if org.get("plano") == "interno":
        return settings.gsheet_webapp_url, settings.gsheet_webapp_key

    return "", ""


def _sincronizar_linha_google_sheet(org: dict[str, Any], item: dict[str, Any]) -> bool:
    gs_url, gs_key = _obter_destino_planilha_org(org)
    if not gs_url or not gs_key or not item.get("username"):
        return False

    user_safe = sanitizar_username_ig(item["username"])
    status_sheet = _MAPA_STATUS_SHEET.get(item.get("status") or "", "Avaliar")
    hoje_br = datetime.now(timezone.utc).strftime("%d/%m/%Y")
    payload_item = {
        "Status": status_sheet,
        "Motivo do descarte": neutralizar_formula_planilha(item.get("motivo_descarte") or ""),
        "Perfil": f"@{user_safe}",
        "Nome": neutralizar_formula_planilha(item.get("nome") or ""),
        "Link": f"https://instagram.com/{user_safe}",
        "Seguidores": item.get("seguidores") or "",
        "Views medianas dos Reels": item.get("mediana_views") or "",
        "Nota (0 a 100)": item.get("nota_ia") if item.get("nota_ia") is not None else "",
        "Por que escolhi": neutralizar_formula_planilha(item.get("justificativa_ia") or ""),
        "Convite pronto": neutralizar_formula_planilha(item.get("convite_sugerido") or ""),
        "Data do convite": hoje_br if item.get("status") == "convidada" else "",
    }
    try:
        resp = httpx.post(
            gs_url,
            json={
                "key": gs_key,
                "atualizar_existente": True,
                "itens": [payload_item],
            },
            timeout=25.0,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return False
        corpo = resp.json()
        return bool(isinstance(corpo, dict) and corpo.get("ok") is True)
    except Exception:
        return False


@router.get("/api/config/convite/{org_id}")
def obter_config_convite(
    org_id: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario, modulo_exigido="influenciadoras")
    return {"config": _ler_config_convite(sb, org_id)}


@router.put("/api/config/convite/{org_id}")
def salvar_config_convite(
    org_id: str,
    body: ConfigConviteRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    membro = _garantir_membro(
        sb, org_id, usuario, modulo_exigido="influenciadoras", escrita=True
    )
    _exigir_papel(membro, {"dono", "admin"})
    detalhes = {
        "mensagem_oficial": body.mensagem_oficial.strip(),
        "marca": body.marca.strip(),
        "oferta": body.oferta.strip(),
        "voucher": body.voucher.strip(),
        "whatsapp": body.whatsapp.strip(),
    }
    sb.table("organizacoes").update({"config_convite": detalhes}).eq("id", org_id).execute()
    return {"ok": True, "config": detalhes}


@router.get("/api/influenciadoras/{org_id}/por-username/{username}")
def obter_influenciadora_por_username(
    org_id: str,
    username: str,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    _garantir_membro(sb, org_id, usuario, modulo_exigido="influenciadoras")
    user = sanitizar_username_ig(username)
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


@router.post("/api/influenciadoras/{org_id}/decidir-por-username")
def decidir_influenciadora_por_username(
    org_id: str,
    body: DecidirUsernameRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    membro = _garantir_membro(
        sb, org_id, usuario, modulo_exigido="influenciadoras", escrita=True
    )
    org = membro.get("organizacoes") or {}
    user = sanitizar_username_ig(body.username)

    res = (
        sb.table("influenciadoras")
        .upsert(
            {
                "org_id": org_id,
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
    sincronizado_sheet = _sincronizar_linha_google_sheet(org, atualizado) if atualizado else False
    return {"influenciadora": atualizado, "google_sheets_atualizado": sincronizado_sheet}


@router.patch("/api/influenciadoras/{org_id}/{item_id}")
def atualizar_influenciadora(
    org_id: str,
    item_id: int,
    body: AtualizarInfluenciadoraRequest,
    usuario: dict[str, Any] = Depends(exigir_usuario_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    membro = _garantir_membro(
        sb, org_id, usuario, modulo_exigido="influenciadoras", escrita=True
    )
    org = membro.get("organizacoes") or {}
    res = (
        sb.table("influenciadoras")
        .update(
            {
                "status": body.status,
                "motivo_descarte": body.motivo_descarte,
                "atualizado_em": datetime.now(timezone.utc).isoformat(),
            }
        )
        .eq("id", item_id)
        .eq("org_id", org_id)
        .execute()
    )
    atualizado = (res.data or [{}])[0]
    sincronizado_sheet = _sincronizar_linha_google_sheet(org, atualizado) if atualizado else False
    return {"influenciadora": atualizado, "google_sheets_atualizado": sincronizado_sheet}


# =============================================================================
# ROTAS EXCLUSIVAS DO WORKER DE COLETA (autenticadas via X-Worker-Token)
# =============================================================================


@router.post("/api/worker/heartbeat")
def worker_heartbeat(
    body: WorkerHeartbeatRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    if body.org_id is not None and not eh_uuid_valido(body.org_id):
        raise HTTPException(status_code=400, detail="org_id do worker invalido.")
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


@router.post("/api/worker/proxima-tarefa")
def worker_proxima_tarefa(
    worker_id: str,
    org_id: str | None = None,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    if not org_id or not eh_uuid_valido(org_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="SONAR_ORG_ID obrigatorio e deve ser um UUID valido para puxar tarefas.",
        )
    sb = get_supabase()
    pendentes = (
        sb.table("fila_tarefas")
        .select("*")
        .eq("status", "pendente")
        .eq("org_id", org_id)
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
        .eq("org_id", org_id)
        .eq("status", "pendente")
        .execute()
    )
    if not atualizada.data:
        return {"tarefa": None}
    return {"tarefa": atualizada.data[0]}


@router.post("/api/worker/tarefas/{tarefa_id}/progresso")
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


@router.post("/api/worker/tarefas/{tarefa_id}/concluir")
def worker_concluir_tarefa(
    tarefa_id: int,
    body: WorkerConcluirRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    sb = get_supabase()
    q = (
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
        .eq("status", "em_execucao")
    )
    if body.worker_id:
        q = q.eq("worker_id", body.worker_id)
    atualizada = q.execute()
    if atualizada.data:
        return {"tarefa": atualizada.data[0]}
    atual = sb.table("fila_tarefas").select("*").eq("id", tarefa_id).limit(1).execute()
    return {"tarefa": (atual.data or [{}])[0]}


@router.get("/api/worker/influenciadoras-estado")
def worker_obter_estado_influenciadoras(
    org_id: str,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    if not eh_uuid_valido(org_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="org_id obrigatorio (UUID) na sincronizacao do worker.",
        )
    sb = get_supabase()
    leitura_em = datetime.now(timezone.utc).isoformat()
    res = (
        sb.table("influenciadoras")
        .select(
            "id,org_id,username,nome,seguidores,mediana_views,nota_ia,justificativa_ia,convite_sugerido,status,motivo_descarte,origem,atualizado_em"
        )
        .eq("org_id", org_id)
        .order("atualizado_em", desc=True)
        .limit(2000)
        .execute()
    )
    return {"org_id": org_id, "lido_em": leitura_em, "itens": res.data or []}


@router.post("/api/worker/resultados/influenciadoras")
def worker_enviar_influenciadoras(
    body: WorkerLoteInfluenciadorasRequest,
    _: None = Depends(exigir_worker_autenticado),
) -> dict[str, Any]:
    if not eh_uuid_valido(body.org_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="org_id invalido para gravacao de resultados.",
        )
    sb = get_supabase()
    if not body.itens:
        return {"salvos": 0}
    alvo_org = body.org_id

    lido_dt: datetime | None = None
    if body.lido_em:
        try:
            lido_dt = datetime.fromisoformat(body.lido_em.replace("Z", "+00:00"))
        except ValueError:
            lido_dt = None

    users = [item.username for item in body.itens if item.username]
    existentes_map: dict[str, dict[str, Any]] = {}
    for i in range(0, len(users), 100):
        bloco = users[i : i + 100]
        ex = (
            sb.table("influenciadoras")
            .select("username,status,motivo_descarte,atualizado_em")
            .eq("org_id", alvo_org)
            .in_("username", bloco)
            .execute()
            .data
            or []
        )
        for row in ex:
            existentes_map[row["username"]] = row

    registros = []
    agora = datetime.now(timezone.utc).isoformat()
    for item in body.itens:
        u = item.username
        atual_row = existentes_map.get(u) or {}
        status_atual = atual_row.get("status")
        motivo_atual = atual_row.get("motivo_descarte")
        atualizado_banco_str = str(atual_row.get("atualizado_em") or "")

        mudou_no_site_durante_ciclo = False
        if lido_dt and atualizado_banco_str:
            try:
                banco_dt = datetime.fromisoformat(atualizado_banco_str.replace("Z", "+00:00"))
                if banco_dt > lido_dt:
                    mudou_no_site_durante_ciclo = True
            except ValueError:
                pass

        status_novo = item.status
        if mudou_no_site_durante_ciclo and status_atual:
            status_final = status_atual
            motivo_final = motivo_atual
        elif status_atual in ("aprovada", "convidada", "descartada", "visitou") and (
            not status_novo or status_novo == "sugerida"
        ):
            status_final = status_atual
            motivo_final = motivo_atual
        else:
            status_final = status_novo or status_atual or "sugerida"
            motivo_final = item.motivo_descarte if item.motivo_descarte is not None else motivo_atual

        reg: dict[str, Any] = {
            "org_id": alvo_org,
            "username": u,
            "status": status_final,
            "origem": item.origem,
            "atualizado_em": atual_row["atualizado_em"] if mudou_no_site_durante_ciclo else agora,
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
        if motivo_final is not None:
            reg["motivo_descarte"] = motivo_final
        registros.append(reg)

    for i in range(0, len(registros), 100):
        sb.table("influenciadoras").upsert(
            registros[i : i + 100], on_conflict="org_id,username"
        ).execute()
    return {"salvos": len(registros)}


app = criar_app(settings)
