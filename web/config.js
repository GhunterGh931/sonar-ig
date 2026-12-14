// Configuracao PUBLICA do Sonar IG (zero segredos neste arquivo).
// Detecta automaticamente se esta rodando localmente ou publicado na nuvem.
const ehLocal =
  window.location.hostname === "127.0.0.1" ||
  window.location.hostname === "localhost";

window.SONAR_CONFIG = {
  APP_NAME: "Sonar IG",
  // Apos publicar o Backend no Render, confira se a URL abaixo bate com o seu servico:
  API_URL: ehLocal
    ? "http://127.0.0.1:8000"
    : "https://sonar-ig-backend.onrender.com",
  SUPABASE_URL: "https://sonyhwngwnsndzxtnifq.supabase.co",
  SUPABASE_PUBLISHABLE_KEY: "sb_publishable_QO3GYz-b6DShW8iv6Gi1IA_eLIAB3Lo",
};
