from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import threading
import time
from typing import Any

from fastapi import HTTPException, Request, status
import httpx
import pyotp
import segno

from .config import settings


def _chave_assinatura() -> bytes:
    base = (
        settings.auth_session_secret
        or f"{settings.supabase_service_role_key}:{settings.worker_shared_secret}:sonar-ig-2fa-v1"
    )
    return hashlib.sha256(base.encode("utf-8")).digest()


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(txt: str) -> bytes:
    pad = "=" * (-len(txt) % 4)
    return base64.urlsafe_b64decode(txt + pad)


def gerar_token_assinado(payload: dict[str, Any], ttl_segundos: int) -> str:
    agora = int(time.time())
    corpo = {
        **payload,
        "iat": agora,
        "exp": agora + ttl_segundos,
    }
    raw = json.dumps(corpo, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = _b64url_encode(raw)
    sig = hmac.new(_chave_assinatura(), b64.encode("ascii"), hashlib.sha256).digest()
    return f"{b64}.{_b64url_encode(sig)}"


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
    return payload


def extrair_ip_cliente(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "desconhecido"


class ControleBruteForce:
    """
    Bloqueia requisicoes por IP e por identificador (email / usuario)
    durante 5 minutos (padrao 300s) apos excesso de tentativas invalidas.
    """

    def __init__(self, max_tentativas: int = 3, bloqueio_segundos: int = 300, janela_segundos: int = 600):
        self.max_tentativas = max(1, max_tentativas)
        self.bloqueio_segundos = max(30, bloqueio_segundos)
        self.janela_segundos = max(self.bloqueio_segundos, janela_segundos)
        self._lock = threading.Lock()
        self._falhas: dict[str, list[float]] = {}
        self._bloqueios: dict[str, float] = {}

    def _chaves(self, ip: str, identificador: str) -> list[str]:
        chaves = [f"ip:{ip}"]
        ident = (identificador or "").strip().lower()
        if ident:
            chaves.append(f"id:{ident}")
        return chaves

    def _limpar_expirados(self, agora: float) -> None:
        expirados = [k for k, ate in self._bloqueios.items() if ate <= agora]
        for k in expirados:
            self._bloqueios.pop(k, None)
            self._falhas.pop(k, None)

    def verificar_bloqueio(self, ip: str, identificador: str) -> None:
        agora = time.time()
        with self._lock:
            self._limpar_expirados(agora)
            restante_max = 0
            for chave in self._chaves(ip, identificador):
                ate = self._bloqueios.get(chave, 0.0)
                if ate > agora:
                    restante_max = max(restante_max, int(ate - agora) + 1)
            if restante_max > 0:
                mins = restante_max // 60
                segs = restante_max % 60
                tempo_txt = f"{mins}m {segs:02d}s" if mins > 0 else f"{segs}s"
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Muitas tentativas invalidas. Acesso bloqueado temporariamente por {tempo_txt}.",
                    headers={"Retry-After": str(restante_max)},
                )

    def registrar_falha(self, ip: str, identificador: str) -> tuple[bool, int]:
        """Retorna (bloqueou_agora, tentativas_restantes)."""
        agora = time.time()
        bloqueou = False
        restantes_min = self.max_tentativas
        with self._lock:
            self._limpar_expirados(agora)
            for chave in self._chaves(ip, identificador):
                hist = [t for t in self._falhas.get(chave, []) if agora - t <= self.janela_segundos]
                hist.append(agora)
                self._falhas[chave] = hist
                rest = max(0, self.max_tentativas - len(hist))
                restantes_min = min(restantes_min, rest)
                if len(hist) >= self.max_tentativas:
                    self._bloqueios[chave] = agora + self.bloqueio_segundos
                    bloqueou = True
        return bloqueou, restantes_min

    def limpar_falhas(self, ip: str, identificador: str) -> None:
        with self._lock:
            for chave in self._chaves(ip, identificador):
                self._falhas.pop(chave, None)
                self._bloqueios.pop(chave, None)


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
    limpo = re.sub(r"\D", "", codigo or "")
    if len(limpo) != 6 or not segredo:
        return False
    totp = pyotp.TOTP(segredo)
    return bool(totp.verify(limpo, valid_window=1))


def autenticar_senha_supabase(email: str, senha: str) -> dict[str, Any] | None:
    """
    Valida email e senha no Supabase Auth via HTTP isolado no servidor
    (sem expor URL/chave ao navegador e sem alterar o cliente singleton).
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
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Falha ao comunicar com o servico de autenticacao.",
        ) from exc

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
