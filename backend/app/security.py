from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request, status
import httpx
import pyotp
import segno

from .config import SECRETS_EXEMPLO_PROIBIDOS, settings

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
USERNAME_IG_RE = re.compile(r"^[a-z0-9._]{2,60}$")


def eh_uuid_valido(valor: str | None) -> bool:
    return bool(valor and UUID_RE.match(valor.strip()))


def _material_segredo() -> bytes:
    seg = (settings.auth_session_secret or "").strip()
    if seg and seg.lower() not in SECRETS_EXEMPLO_PROIBIDOS:
        base = seg
    elif (settings.app_env or "").strip().lower() == "production":
        raise RuntimeError("AUTH_SESSION_SECRET invalido em producao.")
    else:
        base = f"dev-only:{settings.supabase_service_role_key}:{settings.worker_shared_secret}:sonar-ig-v2"
    return base.encode("utf-8")


def _chave_assinatura() -> bytes:
    return hashlib.sha256(_material_segredo() + b":hmac-session").digest()


def _fernet_2fa() -> Fernet:
    digest = hashlib.sha256(_material_segredo() + b":fernet-2fa").digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def cifrar_segredo(texto: str) -> str:
    return _fernet_2fa().encrypt(texto.encode("utf-8")).decode("ascii")


def decifrar_segredo(token_enc: str | None) -> str | None:
    if not token_enc:
        return None
    try:
        return _fernet_2fa().decrypt(token_enc.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def gerar_token_assinado(payload: dict[str, Any], ttl_segundos: int) -> str:
    agora_f = time.time()
    agora = int(agora_f)
    corpo = {
        "jti": secrets.token_urlsafe(18),
        **payload,
        "iat": agora,
        "iat_f": agora_f,
        "exp": agora + ttl_segundos,
    }
    raw = json.dumps(corpo, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = _b64url_encode(raw)
    sig = hmac.new(_chave_assinatura(), b64.encode("ascii"), hashlib.sha256).digest()
    return f"{b64}.{_b64url_encode(sig)}"


class RegistroRevogacaoTokens:
    """Cache em memoria complementar ao banco (defesa em profundidade)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jtis: dict[str, int] = {}
        self._corte_usuario: dict[str, float] = {}
        self._versao_minima: dict[str, int] = {}

    def _limpar(self, agora: int) -> None:
        exp = [k for k, v in self._jtis.items() if v <= agora]
        for k in exp:
            self._jtis.pop(k, None)

    def revogar_token(self, jti: str, exp: int) -> None:
        if not jti:
            return
        agora = int(time.time())
        with self._lock:
            self._limpar(agora)
            self._jtis[jti] = max(int(exp), agora + 60)

    def revogar_usuario(self, user_id: str, versao_minima: int | None = None) -> None:
        if not user_id:
            return
        uid = str(user_id)
        agora_f = time.time()
        with self._lock:
            self._corte_usuario[uid] = agora_f
            if versao_minima is not None:
                self._versao_minima[uid] = int(versao_minima)

    def esta_revogado(self, payload: dict[str, Any]) -> bool:
        agora = int(time.time())
        jti = str(payload.get("jti") or "")
        sub = str(payload.get("sub") or "")
        iat_f = float(payload.get("iat_f") or payload.get("iat") or 0.0)
        ver = payload.get("ver")
        with self._lock:
            self._limpar(agora)
            if jti and jti in self._jtis:
                return True
            if ver is not None and sub in self._versao_minima:
                if int(ver) < self._versao_minima[sub]:
                    return True
            corte = self._corte_usuario.get(sub)
            if corte is not None and iat_f <= corte:
                if ver is None or sub not in self._versao_minima or int(ver) < self._versao_minima[sub]:
                    return True
        return False


registro_revogacao = RegistroRevogacaoTokens()


def validar_token_assinado(token: str, tipo_esperado: str) -> dict[str, Any]:
    if not token or "." not in token:
        raise ValueError("Formato de token invalido.")
    b64, sig_b64 = token.split(".", 1)
    esperado = hmac.new(_chave_assinatura(), b64.encode("ascii"), hashlib.sha256).digest()
    recebido = _b64url_decode(sig_b64)
    if not hmac.compare_digest(esperado, recebido):
        raise ValueError("Assinatura de token invalida.")
    payload = json.loads(_b64url_decode(b64).decode("utf-8"))
    if payload.get("typ") != tipo_esperado:
        raise ValueError("Tipo de token invalido.")
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ValueError("Token expirado.")
    if registro_revogacao.esta_revogado(payload):
        raise ValueError("Token revogado.")
    return payload


def sanitizar_username_ig(valor: str) -> str:
    limpo = (valor or "").strip().lstrip("@").strip("/").lower()
    if not USERNAME_IG_RE.match(limpo):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username invalido. Use apenas letras, numeros, ponto e underline (2 a 60 caracteres).",
        )
    return limpo


def neutralizar_formula_planilha(valor: Any) -> str:
    s = str(valor or "")
    if not s:
        return ""
    inicio = s.lstrip()
    if inicio and inicio[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{s}"
    return s


def extrair_ip_cliente(request: Request) -> str:
    """
    Extrai IP real sem confiar no item mais a esquerda de X-Forwarded-For
    (controlado pelo cliente). Prioriza CF-Connecting-IP (Cloudflare/Render)
    e cai para o socket direto.
    """
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip
    true_ip = (request.headers.get("true-client-ip") or "").strip()
    if true_ip:
        return true_ip
    if request.client and request.client.host:
        return request.client.host
    return "desconhecido"


class ControleBruteForce:
    """
    Reserva tentativas de forma atomica ANTES da autenticacao (fecha corrida paralela A7),
    isola bloqueio por IP e par (IP, conta) para impedir DoS contra vitimas de outro IP (M2),
    e expira chaves antigas com teto de memoria.
    """

    def __init__(
        self,
        max_tentativas: int = 3,
        bloqueio_segundos: int = 300,
        janela_segundos: int = 600,
        max_tentativas_conta_global: int = 15,
        max_chaves: int = 10_000,
    ):
        self.max_tentativas = max(1, max_tentativas)
        self.bloqueio_segundos = max(30, bloqueio_segundos)
        self.janela_segundos = max(self.bloqueio_segundos, janela_segundos)
        self.max_tentativas_conta_global = max(self.max_tentativas * 3, max_tentativas_conta_global)
        self.max_chaves = max(100, max_chaves)
        self._lock = threading.Lock()
        self._falhas: dict[str, list[float]] = {}
        self._bloqueios: dict[str, float] = {}

    def _chaves_com_limites(self, ip: str, identificador: str) -> list[tuple[str, int]]:
        chaves: list[tuple[str, int]] = [(f"ip:{ip}", self.max_tentativas)]
        ident = (identificador or "").strip().lower()
        if ident:
            chaves.append((f"par:{ip}:{ident}", self.max_tentativas))
            chaves.append((f"conta:{ident}", self.max_tentativas_conta_global))
        return chaves

    def _limpar_expirados(self, agora: float) -> None:
        exp_bloq = [k for k, ate in self._bloqueios.items() if ate <= agora]
        for k in exp_bloq:
            self._bloqueios.pop(k, None)

        exp_falhas = []
        for k, hist in list(self._falhas.items()):
            novo = [t for t in hist if agora - t <= self.janela_segundos]
            if novo:
                self._falhas[k] = novo
            else:
                exp_falhas.append(k)
        for k in exp_falhas:
            self._falhas.pop(k, None)

        if len(self._falhas) > self.max_chaves:
            ordenadas = sorted(self._falhas.items(), key=lambda kv: kv[1][-1] if kv[1] else 0.0)
            excesso = len(self._falhas) - self.max_chaves
            for k, _ in ordenadas[:excesso]:
                self._falhas.pop(k, None)

    def _erro_429(self, restante_seg: int) -> HTTPException:
        mins = restante_seg // 60
        segs = restante_seg % 60
        tempo_txt = f"{mins}m {segs:02d}s" if mins > 0 else f"{segs}s"
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Muitas tentativas invalidas. Acesso bloqueado temporariamente por {tempo_txt}.",
            headers={"Retry-After": str(restante_seg)},
        )

    def verificar_bloqueio(self, ip: str, identificador: str, _agora: float | None = None) -> None:
        agora = time.time() if _agora is None else _agora
        with self._lock:
            self._limpar_expirados(agora)
            restante_max = 0
            for chave, _ in self._chaves_com_limites(ip, identificador):
                ate = self._bloqueios.get(chave, 0.0)
                if ate > agora:
                    restante_max = max(restante_max, int(ate - agora) + 1)
            if restante_max > 0:
                raise self._erro_429(restante_max)

    def reservar_tentativa(self, ip: str, identificador: str, _agora: float | None = None) -> float:
        """
        Reserva atomicamente 1 tentativa antes de executar operacao cara/externa.
        Se o limite ja foi atingido (inclusive por requisicoes paralelas em voo), levanta 429 imediatamente.
        """
        agora = time.time() if _agora is None else _agora
        # Garante identificador unico de slot mesmo no mesmo microssegundo
        slot = agora + (secrets.randbelow(1000) * 1e-9)
        with self._lock:
            self._limpar_expirados(agora)
            restante_max = 0
            chaves_lim = self._chaves_com_limites(ip, identificador)
            for chave, _ in chaves_lim:
                ate = self._bloqueios.get(chave, 0.0)
                if ate > agora:
                    restante_max = max(restante_max, int(ate - agora) + 1)
            if restante_max > 0:
                raise self._erro_429(restante_max)

            for chave, limite in chaves_lim:
                hist = self._falhas.get(chave, [])
                if len(hist) >= limite:
                    self._bloqueios[chave] = agora + self.bloqueio_segundos
                    raise self._erro_429(self.bloqueio_segundos)

            for chave, _ in chaves_lim:
                self._falhas.setdefault(chave, []).append(slot)
        return slot

    def confirmar_sucesso(self, ip: str, identificador: str, slot: float | None = None) -> None:
        ident = (identificador or "").strip().lower()
        with self._lock:
            self._falhas.pop(f"ip:{ip}", None)
            self._bloqueios.pop(f"ip:{ip}", None)
            if ident:
                self._falhas.pop(f"par:{ip}:{ident}", None)
                self._bloqueios.pop(f"par:{ip}:{ident}", None)
                if slot is not None and f"conta:{ident}" in self._falhas:
                    rest = [t for t in self._falhas[f"conta:{ident}"] if t != slot]
                    if rest:
                        self._falhas[f"conta:{ident}"] = rest
                    else:
                        self._falhas.pop(f"conta:{ident}", None)

    def confirmar_falha(self, ip: str, identificador: str, _agora: float | None = None) -> tuple[bool, int]:
        """Consolida bloqueio caso o slot reservado tenha atingido o limite."""
        agora = time.time() if _agora is None else _agora
        bloqueou = False
        restantes_min = self.max_tentativas
        with self._lock:
            for chave, limite in self._chaves_com_limites(ip, identificador):
                hist = self._falhas.get(chave, [])
                rest = max(0, limite - len(hist))
                restantes_min = min(restantes_min, rest)
                if len(hist) >= limite:
                    self._bloqueios[chave] = agora + self.bloqueio_segundos
                    bloqueou = True
        return bloqueou, restantes_min

    # Compatibilidade com chamadas diretas legadas em testes unitarios
    def registrar_falha(self, ip: str, identificador: str, _agora: float | None = None) -> tuple[bool, int]:
        agora = time.time() if _agora is None else _agora
        with self._lock:
            self._limpar_expirados(agora)
            bloqueou = False
            restantes_min = self.max_tentativas
            for chave, limite in self._chaves_com_limites(ip, identificador):
                hist = self._falhas.setdefault(chave, [])
                hist.append(agora)
                rest = max(0, limite - len(hist))
                restantes_min = min(restantes_min, rest)
                if len(hist) >= limite:
                    self._bloqueios[chave] = agora + self.bloqueio_segundos
                    bloqueou = True
            return bloqueou, restantes_min

    def limpar_falhas(self, ip: str, identificador: str) -> None:
        self.confirmar_sucesso(ip, identificador)


controle_brute_force = ControleBruteForce(
    max_tentativas=settings.login_max_tentativas,
    bloqueio_segundos=settings.login_bloqueio_segundos,
)


def gerar_segredo_totp() -> str:
    return pyotp.random_base32()


def gerar_qr_code_data_uri(email: str, segredo: str, issuer: str = "Sonar IG") -> str:
    uri = pyotp.TOTP(segredo).provisioning_uri(name=email, issuer_name=issuer)
    qr = segno.make(uri, error="m")
    return qr.svg_data_uri(scale=6, border=2, dark="#0b0f17", light="#ffffff")


def verificar_codigo_totp(segredo: str, codigo: str) -> bool:
    ok, _ = verificar_e_obter_passo_totp(segredo, codigo, ultimo_passo=None)
    return ok


def verificar_e_obter_passo_totp(
    segredo: str,
    codigo: str,
    ultimo_passo: int | None = None,
) -> tuple[bool, int]:
    limpo = re.sub(r"\D", "", codigo or "")
    if len(limpo) != 6 or not segredo:
        return False, 0
    totp = pyotp.TOTP(segredo)
    passo_atual = int(time.time()) // 30
    for offset in (-1, 0, 1):
        passo = passo_atual + offset
        esperado = totp.at(passo * 30)
        if hmac.compare_digest(esperado, limpo):
            if ultimo_passo is not None and passo <= int(ultimo_passo):
                return False, 0
            return True, passo
    return False, 0


def limpar_totp_legado_app_metadata(sb: Any, user_id: str, app_meta_atual: dict[str, Any] | None = None) -> None:
    """
    Garante que totp_secret e totp_pending_secret sejam APAGADOS (enviando None)
    do app_metadata do Supabase Auth para nunca irem ao JWT do usuario (C1 / A1).
    """
    if app_meta_atual is not None and not any(
        app_meta_atual.get(k) is not None
        for k in ("totp_secret", "totp_pending_secret", "totp_enabled", "totp_configurado_em")
    ):
        return
    try:
        sb.auth.admin.update_user_by_id(
            user_id,
            {
                "app_metadata": {
                    "totp_secret": None,
                    "totp_pending_secret": None,
                    "totp_enabled": None,
                    "totp_configurado_em": None,
                }
            },
        )
    except Exception:
        pass


def obter_estado_2fa_banco(sb: Any, user_id: str) -> dict[str, Any]:
    res = (
        sb.table("seguranca_2fa")
        .select("user_id, totp_secret_enc, totp_enabled, ultimo_passo_totp, sessao_versao")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    if res.data:
        return res.data[0]
    return {
        "user_id": user_id,
        "totp_secret_enc": None,
        "totp_enabled": False,
        "ultimo_passo_totp": 0,
        "sessao_versao": 1,
    }


def registrar_sessao_banco(
    sb: Any,
    *,
    jti: str,
    user_id: str,
    tipo: str,
    ttl_segundos: int,
    sessao_versao: int = 1,
    totp_pending_plain: str | None = None,
) -> None:
    expira = (datetime.now(timezone.utc) + timedelta(seconds=ttl_segundos)).isoformat()
    sb.table("seguranca_sessoes").insert(
        {
            "jti": jti,
            "user_id": user_id,
            "tipo": tipo,
            "sessao_versao": sessao_versao,
            "totp_pending_enc": cifrar_segredo(totp_pending_plain) if totp_pending_plain else None,
            "revogado": False,
            "expira_em": expira,
        }
    ).execute()


def autenticar_senha_supabase(email: str, senha: str) -> dict[str, Any] | None:
    """
    Valida email e senha no Supabase Auth via HTTP isolado no servidor.
    Trata erros 429 e 5xx do Supabase como 503 para nao punir o usuario com bloqueio (B10).
    """
    if not settings.supabase_configurado:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Supabase nao configurado no backend.",
        )
    url = f"{settings.supabase_url.rstrip('/')}/auth/v1/token?grant_type=password"
    try:
        resp = httpx.post(
            url,
            headers={
                "apikey": settings.supabase_service_role_key,
                "Authorization": f"Bearer {settings.supabase_service_role_key}",
                "Content-Type": "application/json",
            },
            json={"email": email, "password": senha},
            timeout=15.0,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Falha ao comunicar com o servico de autenticacao.",
        ) from exc

    if resp.status_code == 429 or resp.status_code >= 500:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Servico de autenticacao temporariamente indisponivel.",
        )
    if resp.status_code != 200:
        return None
    dados = resp.json()
    user = dados.get("user") or {}
    if not user.get("id"):
        return None
    return {
        "id": user["id"],
        "email": (user.get("email") or email).strip().lower(),
        "app_metadata": user.get("app_metadata") or {},
    }


# =============================================================================
# AUDITORIA COMPLETA DE IPS, REDE, DISPOSITIVO E TENTATIVAS DE ACESSO
# =============================================================================

FERRAMENTAS_AUTOMACAO_RE = re.compile(
    r"(sqlmap|nikto|nmap|masscan|gobuster|dirbuster|ffuf|wfuzz|burp|owasp|zaproxy|"
    r"nuclei|hydra|medusa|curl/|wget/|python-requests|python-httpx|aiohttp|urllib|"
    r"go-http-client|postmanruntime|insomnia|axios/|node-fetch|undici|"
    r"headlesschrome|playwright|puppeteer|selenium|phantomjs|scrapy)",
    re.IGNORECASE,
)


def classificar_user_agent(ua: str) -> dict[str, Any]:
    s = (ua or "").strip()
    sl = s.lower()
    eh_ferramenta = bool(FERRAMENTAS_AUTOMACAO_RE.search(s)) or not s

    if "windows" in sl:
        so = "Windows"
    elif "android" in sl:
        so = "Android"
    elif "iphone" in sl or "ipad" in sl or "ios" in sl:
        so = "iOS"
    elif "mac os x" in sl or "macintosh" in sl:
        so = "macOS"
    elif "linux" in sl:
        so = "Linux"
    else:
        so = "Outro/Script"

    if eh_ferramenta and so == "Outro/Script":
        m = FERRAMENTAS_AUTOMACAO_RE.search(s)
        navegador = f"Script/Bot ({m.group(1)})" if m else "Sem User-Agent"
    elif "edg/" in sl:
        navegador = "Edge"
    elif "opr/" in sl or "opera" in sl:
        navegador = "Opera"
    elif "chrome/" in sl and "chromium" not in sl:
        navegador = "Chrome"
    elif "firefox/" in sl:
        navegador = "Firefox"
    elif "safari/" in sl:
        navegador = "Safari"
    else:
        navegador = s[:40] if s else "Desconhecido"

    tipo_disp = (
        "Automacao/CLI"
        if eh_ferramenta
        else ("Mobile" if so in ("Android", "iOS") or "mobile" in sl else "Desktop")
    )
    return {
        "sistema_operacional": so,
        "navegador": navegador,
        "tipo_dispositivo": tipo_disp,
        "eh_automacao_ou_ferramenta": eh_ferramenta,
    }


def extrair_contexto_requisicao(request: Request, telemetria_cliente: dict[str, Any] | None = None) -> dict[str, Any]:
    hdr = request.headers
    ip_real = extrair_ip_cliente(request)
    cf_ip = (hdr.get("cf-connecting-ip") or "").strip() or None
    xff = (hdr.get("x-forwarded-for") or "").strip()[:300] or None
    x_real = (hdr.get("x-real-ip") or "").strip()[:80] or None

    primeiro_xff = xff.split(",")[0].strip() if xff else None
    spoofing_xff = bool(cf_ip and primeiro_xff and primeiro_xff != cf_ip)

    cf_ray = (hdr.get("cf-ray") or "").strip()[:64] or None
    datacenter_pop = cf_ray.split("-")[-1] if (cf_ray and "-" in cf_ray) else None

    pais = (hdr.get("cf-ipcountry") or hdr.get("x-vercel-ip-country") or "").strip()[:10] or None
    cidade = (hdr.get("cf-ipcity") or hdr.get("x-vercel-ip-city") or "").strip()[:80] or None
    regiao = (hdr.get("cf-region") or hdr.get("x-vercel-ip-country-region") or "").strip()[:80] or None
    fuso_rede = (hdr.get("cf-timezone") or hdr.get("x-vercel-ip-timezone") or "").strip()[:80] or None

    ua = (hdr.get("user-agent") or "").strip()[:500]
    info_ua = classificar_user_agent(ua)
    origem = (hdr.get("origin") or hdr.get("referer") or "").strip()[:250] or None

    detalhes: dict[str, Any] = {
        **info_ua,
        "ip_cloudflare": cf_ip,
        "ip_socket": request.client.host if (request.client and request.client.host) else None,
        "x_forwarded_for": xff,
        "x_real_ip": x_real,
        "spoofing_xff_detectado": spoofing_xff,
        "pais": pais,
        "cidade": cidade,
        "regiao": regiao,
        "fuso_rede": fuso_rede,
        "cf_ray": cf_ray,
        "datacenter_edge": datacenter_pop,
        "accept_language": (hdr.get("accept-language") or "").strip()[:160] or None,
        "sec_ch_ua": (hdr.get("sec-ch-ua") or "").strip()[:200] or None,
        "sec_ch_ua_platform": (hdr.get("sec-ch-ua-platform") or "").strip()[:80] or None,
        "sec_ch_ua_mobile": (hdr.get("sec-ch-ua-mobile") or "").strip()[:20] or None,
        "sec_fetch_site": (hdr.get("sec-fetch-site") or "").strip()[:40] or None,
        "sec_fetch_mode": (hdr.get("sec-fetch-mode") or "").strip()[:40] or None,
        "sec_fetch_dest": (hdr.get("sec-fetch-dest") or "").strip()[:40] or None,
        "referer": (hdr.get("referer") or "").strip()[:300] or None,
        "host_alvo": (hdr.get("host") or "").strip()[:120] or None,
        "protocolo": (hdr.get("x-forwarded-proto") or request.url.scheme or "").strip()[:20],
        "query_params_nomes": list(request.query_params.keys())[:20],
    }
    if telemetria_cliente:
        detalhes["telemetria_navegador"] = telemetria_cliente

    # Remove chaves None para economizar espaco mantendo 100% do que veio preenchido
    detalhes_limpos = {k: v for k, v in detalhes.items() if v is not None and v != []}

    return {
        "ip": ip_real,
        "pais": pais,
        "metodo": request.method[:12],
        "rota": str(request.url.path)[:200],
        "user_agent": ua or None,
        "origem": origem,
        "detalhes": detalhes_limpos,
    }


class _LimitadorLogsAuditoria:
    """
    Impede Log Flooding DoS (ex.: scanner disparando 10.000 erros 401/404 por minuto),
    garantindo gravacao das primeiras ocorrencias de cada IP e throttle de sessao ativa.
    """

    def __init__(self, max_por_ip_minuto: int = 25, intervalo_sessao_seg: int = 900) -> None:
        self.max_por_ip_minuto = max_por_ip_minuto
        self.intervalo_sessao_seg = intervalo_sessao_seg
        self._lock = threading.Lock()
        self._ip_eventos: dict[str, list[float]] = {}
        self._sessao_vista: dict[str, float] = {}

    def autorizar_gravacao(self, ip: str, evento: str, jti_sessao: str | None = None) -> bool:
        agora = time.time()
        with self._lock:
            if len(self._ip_eventos) > 5000:
                self._ip_eventos.clear()
            if len(self._sessao_vista) > 5000:
                self._sessao_vista.clear()

            if evento == "sessao_ativa_painel" and jti_sessao:
                ultimo = self._sessao_vista.get(jti_sessao, 0.0)
                if agora - ultimo < self.intervalo_sessao_seg:
                    return False
                self._sessao_vista[jti_sessao] = agora
                return True

            hist = [t for t in self._ip_eventos.get(ip, []) if agora - t <= 60.0]
            if len(hist) >= self.max_por_ip_minuto:
                return False
            hist.append(agora)
            self._ip_eventos[ip] = hist
            return True


limitador_logs_auditoria = _LimitadorLogsAuditoria()


def registrar_log_acesso(
    sb: Any,
    request: Request,
    *,
    evento: str,
    sucesso: bool,
    status_http: int,
    email_tentado: str | None = None,
    user_id: str | None = None,
    motivo: str | None = None,
    telemetria_cliente: dict[str, Any] | None = None,
    jti_sessao: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """
    Persiste tentativa ou acesso na tabela seguranca_logs_acesso sem nunca salvar senha ou token
    e sem derrubar a requisicao principal caso a tabela ainda nao exista.
    """
    try:
        ctx = extrair_contexto_requisicao(request, telemetria_cliente=telemetria_cliente)
        if not limitador_logs_auditoria.autorizar_gravacao(ctx["ip"], evento, jti_sessao=jti_sessao):
            return
        # Marca no state da request para o middleware nao duplicar o registro
        request.state.auditoria_registrada = True

        detalhes = ctx["detalhes"]
        if extra:
            detalhes.update(extra)

        email_limpo = (email_tentado or "").strip().lower()[:120] or None
        uid_valido = user_id if eh_uuid_valido(user_id) else None

        sb.table("seguranca_logs_acesso").insert(
            {
                "evento": evento[:80],
                "sucesso": bool(sucesso),
                "status_http": int(status_http),
                "ip": ctx["ip"][:80],
                "pais": ctx["pais"],
                "email_tentado": email_limpo,
                "user_id": uid_valido,
                "metodo": ctx["metodo"],
                "rota": ctx["rota"],
                "user_agent": ctx["user_agent"],
                "origem": ctx["origem"],
                "motivo": (motivo or "").strip()[:300] or None,
                "detalhes": detalhes,
            }
        ).execute()
    except Exception:
        pass
