// Configuracao PUBLICA do Sonar IG (zero credenciais de banco neste arquivo).
// Toda autenticacao (incluindo 2FA e bloqueio brute force) e dados passam pela API do Backend.
const ehLocal =
  window.location.hostname === "127.0.0.1" ||
  window.location.hostname === "localhost";

window.SONAR_CONFIG = {
  APP_NAME: "Sonar IG",
  API_URL: ehLocal
    ? "http://127.0.0.1:8000"
    : "https://sonar-ig-backend.onrender.com",
};
