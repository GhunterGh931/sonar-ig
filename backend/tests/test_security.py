"""
Suite automatizada de testes de seguranca do Sonar IG.
Cobre os vetores auditados contra o checklist de pentest:
- Brute force (3 tentativas -> bloqueio HTTP 429 por 5 minutos)
- 2FA TOTP obrigatorio e rejeicao de tokens sem 2FA / pre_auth / Supabase direto
- Revogacao real de token no logout e no reset de 2FA
- Limite de tamanho de input e limite de payload HTTP (413)
- Protecao contra Mass Assignment (campos extras -> 422)
- Sanitizacao estrita de username (bloqueio de XSS / URL externa)
- Ausencia de credenciais/URL do Supabase no frontend e na extensao
- Ausencia de segredos hardcoded no backend
"""
from pathlib import Path
import sys
import unittest

from fastapi.testclient import TestClient
import pyotp

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.main import app  # noqa: E402
from app.security import (  # noqa: E402
    ControleBruteForce,
    gerar_qr_code_data_uri,
    gerar_segredo_totp,
    gerar_token_assinado,
    registro_revogacao,
    sanitizar_username_ig,
    validar_token_assinado,
    verificar_codigo_totp,
)


class TestSegurancaSonarIG(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(app)

    def test_totp_e_qrcode(self) -> None:
        seg = gerar_segredo_totp()
        qr = gerar_qr_code_data_uri("maria@agencia.com", seg)
        self.assertTrue(qr.startswith("data:image/svg+xml;"))
        self.assertTrue(verificar_codigo_totp(seg, pyotp.TOTP(seg).now()))
        self.assertFalse(verificar_codigo_totp(seg, "000000"))

    def test_brute_force_bloqueia_5_minutos(self) -> None:
        bf = ControleBruteForce(max_tentativas=3, bloqueio_segundos=300)
        bloq1, r1 = bf.registrar_falha("10.0.0.1", "maria@agencia.com")
        self.assertFalse(bloq1)
        self.assertEqual(r1, 2)
        bloq2, r2 = bf.registrar_falha("10.0.0.1", "maria@agencia.com")
        self.assertFalse(bloq2)
        self.assertEqual(r2, 1)
        bloq3, r3 = bf.registrar_falha("10.0.0.1", "maria@agencia.com")
        self.assertTrue(bloq3)
        self.assertEqual(r3, 0)
        with self.assertRaises(Exception) as ctx:
            bf.verificar_bloqueio("10.0.0.1", "maria@agencia.com")
        self.assertEqual(getattr(ctx.exception, "status_code", None), 429)
        self.assertGreaterEqual(int(ctx.exception.headers.get("Retry-After", "0")), 295)

    def test_rejeita_tokens_sem_2fa_ou_externos(self) -> None:
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        pre = gerar_token_assinado({"typ": "pre_auth", "sub": "u1", "email": "a@b.com"}, 300)
        r_pre = self.client.get("/api/me", headers={"Authorization": f"Bearer {pre}"})
        self.assertEqual(r_pre.status_code, 401)
        r_sb = self.client.get(
            "/api/me",
            headers={"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.fake"},
        )
        self.assertEqual(r_sb.status_code, 401)

    def test_revogacao_real_no_logout_e_por_usuario(self) -> None:
        tok = gerar_token_assinado(
            {"typ": "session", "sub": "user-logout-1", "email": "maria@agencia.com", "mfa": True},
            3600,
        )
        payload = validar_token_assinado(tok, tipo_esperado="session")
        self.assertEqual(payload["sub"], "user-logout-1")

        # Logout revoga o token imediatamente
        r_out = self.client.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"})
        self.assertEqual(r_out.status_code, 200)
        with self.assertRaises(ValueError):
            validar_token_assinado(tok, tipo_esperado="session")

        # Reset de 2FA revoga todas as sessoes anteriores do usuario
        tok2 = gerar_token_assinado(
            {"typ": "session", "sub": "user-reset-2", "email": "maria@agencia.com", "mfa": True},
            3600,
        )
        registro_revogacao.revogar_usuario("user-reset-2")
        with self.assertRaises(ValueError):
            validar_token_assinado(tok2, tipo_esperado="session")

    def test_mass_assignment_e_limite_de_input(self) -> None:
        # Campo extra no login (mass assignment) -> 422
        r_extra = self.client.post(
            "/api/auth/login",
            json={"email": "a@b.com", "senha": "123456", "papel": "admin", "super_admin": True},
        )
        self.assertEqual(r_extra.status_code, 422)

        # Payload gigante -> 413
        r_big = self.client.post(
            "/api/auth/login",
            content=b"a" * (1024 * 1024 + 100),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(r_big.status_code, 413)

    def test_sanitizacao_username_bloqueia_xss_e_url(self) -> None:
        self.assertEqual(sanitizar_username_ig("@Cheirin.Bao_Oficial"), "cheirin.bao_oficial")
        for ruim in [
            "<script>alert(1)</script>",
            "https://evil.com/tracker.png",
            "user com espaco",
            "user' onclick='alert(1)",
        ]:
            with self.assertRaises(Exception):
                sanitizar_username_ig(ruim)

    def test_headers_seguranca_e_zero_supabase_no_frontend(self) -> None:
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("Referrer-Policy"), "no-referrer")

        alvos = list((ROOT / "web").glob("*.js")) + list((ROOT / "web").glob("*.html")) + list((ROOT / "extensao-chrome").glob("*.js"))
        for arq in alvos:
            txt = arq.read_text(encoding="utf-8", errors="ignore")
            self.assertNotIn("supabase.co", txt, f"URL Supabase encontrada em {arq}")
            self.assertNotIn("sb_publishable", txt, f"Chave Supabase encontrada em {arq}")
            self.assertNotIn("@supabase/supabase-js", txt, f"SDK Supabase encontrado em {arq}")

        cfg_txt = (ROOT / "backend" / "app" / "config.py").read_text(encoding="utf-8")
        self.assertNotIn("cheirinbao-2026", cfg_txt, "Segredo hardcoded encontrado em config.py")


if __name__ == "__main__":
    unittest.main()
