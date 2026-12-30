import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()

SECRETS_EXEMPLO_PROIBIDOS = {
    "troque_por_outro_segredo_forte_aqui",
    "troque_por_um_segredo_forte_aqui",
    "sua_service_role_key_aqui",
    "changeme",
    "secret",
    "cheirinbao-2026",
}


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "Sonar IG")
    app_env: str = os.getenv("APP_ENV", "development")
    cors_origins: tuple[str, ...] = tuple(
        origin.strip()
        for origin in os.getenv(
            "CORS_ORIGINS",
            "http://localhost:5500,http://127.0.0.1:5500,http://localhost:8080",
        ).split(",")
        if origin.strip()
    )
    chrome_extension_id: str = os.getenv("CHROME_EXTENSION_ID", "").strip()
    supabase_url: str = os.getenv("SUPABASE_URL", "").strip()
    supabase_service_role_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    worker_shared_secret: str = os.getenv("WORKER_SHARED_SECRET", "").strip()
    auth_session_secret: str = os.getenv("AUTH_SESSION_SECRET", "").strip()
    login_max_tentativas: int = int(os.getenv("LOGIN_MAX_TENTATIVAS", "3"))
    login_bloqueio_segundos: int = int(os.getenv("LOGIN_BLOQUEIO_SEGUNDOS", "300"))
    sessao_ttl_segundos: int = int(os.getenv("SESSAO_TTL_SEGUNDOS", "43200"))
    gsheet_webapp_url: str = os.getenv("GSHEET_WEBAPP_URL", "").strip()
    gsheet_webapp_key: str = os.getenv("GSHEET_WEBAPP_KEY", "").strip()
    gsheet_org_id: str = os.getenv("GSHEET_ORG_ID", "").strip()
    super_admin_emails: tuple[str, ...] = tuple(
        email.strip().lower()
        for email in os.getenv("SUPER_ADMIN_EMAILS", "gabriel.gf931@gmail.com").split(",")
        if email.strip()
    )
    super_admin_user_ids: tuple[str, ...] = tuple(
        uid.strip().lower()
        for uid in os.getenv("SUPER_ADMIN_USER_IDS", "").split(",")
        if uid.strip()
    )

    @property
    def supabase_configurado(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key)


def validar_configuracao_producao(cfg: Settings) -> None:
    if (cfg.app_env or "").strip().lower() != "production":
        return
    seg = (cfg.auth_session_secret or "").strip()
    if (
        not seg
        or len(seg.encode("utf-8")) < 32
        or seg.lower() in SECRETS_EXEMPLO_PROIBIDOS
    ):
        raise RuntimeError(
            "AUTH_SESSION_SECRET ausente, fraco (<32 bytes) ou com valor de exemplo em producao."
        )


settings = Settings()
