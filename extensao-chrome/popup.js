const SUPABASE_URL = "https://sonyhwngwnsndzxtnifq.supabase.co";
const SUPABASE_KEY = "sb_publishable_QO3GYz-b6DShW8iv6Gi1IA_eLIAB3Lo";
const API_URL = "https://sonar-ig-backend.onrender.com";

function atualizarTela(sessao) {
  const logado = Boolean(sessao && sessao.access_token);
  document.getElementById("view-login").classList.toggle("hidden", logado);
  document.getElementById("view-logado").classList.toggle("hidden", !logado);
  if (logado) {
    document.getElementById("status-user").textContent =
      `Conectado como ${sessao.email} (${sessao.org_nome || "Agencia"})`;
  }
}

chrome.storage.local.get(["sonar_sessao"], (res) => atualizarTela(res.sonar_sessao));

document.getElementById("btn-abrir-painel").addEventListener("click", () => {
  chrome.tabs.create({ url: "https://sonar-ig.vercel.app" });
});

document.getElementById("btn-entrar").addEventListener("click", async () => {
  const email = document.getElementById("email").value.trim();
  const password = document.getElementById("senha").value;
  const msg = document.getElementById("msg");
  msg.textContent = "Conectando...";

  try {
    const authResp = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=password`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        apikey: SUPABASE_KEY,
      },
      body: JSON.stringify({ email, password }),
    });
    const authData = await authResp.json();
    if (!authResp.ok || !authData.access_token) {
      throw new Error(authData.error_description || authData.msg || "Login invalido");
    }

    const meResp = await fetch(`${API_URL}/api/me`, {
      headers: { Authorization: `Bearer ${authData.access_token}` },
    });
    const meData = await meResp.json();
    const org = (meData.organizacoes || [])[0];
    const sessao = {
      access_token: authData.access_token,
      email,
      org_id: meData.super_admin ? "todas" : (org ? org.id : ""),
      org_nome: meData.super_admin ? "Gerente Geral" : (org ? org.nome : "Agencia"),
    };
    chrome.storage.local.set({ sonar_sessao: sessao }, () => {
      msg.textContent = "";
      atualizarTela(sessao);
    });
  } catch (err) {
    msg.textContent = `Erro: ${err.message}`;
  }
});

document.getElementById("btn-sair").addEventListener("click", () => {
  chrome.storage.local.remove(["sonar_sessao"], () => atualizarTela(null));
});
