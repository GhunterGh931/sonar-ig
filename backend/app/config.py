import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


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
    supabase_url: str = os.getenv("SUPABASE_URL", "").strip()
    supabase_service_role_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    worker_shared_secret: str = os.getenv("WORKER_SHARED_SECRET", "").strip()
    auth_session_secret: str = os.getenv("AUTH_SESSION_SECRET", "").strip()
    login_max_tentativas: int = int(os.getenv("LOGIN_MAX_TENTATIVAS", "3"))
    login_bloqueio_segundos: int = int(os.getenv("LOGIN_BLOQUEIO_SEGUNDOS", "300"))
    sessao_ttl_segundos: int = int(os.getenv("SESSAO_TTL_SEGUNDOS", "43200"))
    gsheet_webapp_url: str = os.getenv("GSHEET_WEBAPP_URL", "").strip()
    gsheet_webapp_key: str = os.getenv("GSHEET_WEBAPP_KEY", "cheirinbao-2026").strip()
    super_admin_emails: tuple[str, ...] = tuple(
        email.strip().lower()
        for email in os.getenv("SUPER_ADMIN_EMAILS", "gabriel.gf931@gmail.com").split(",")
        if email.strip()
    )

    @property
    def supabase_configurado(self) -> bool:
        return bool(self.supabase_url and self.supabase_service_role_key)


settings = Settings()
