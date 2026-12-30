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
  const senha = document.getElementById("senha").value;
  const codigo = (document.getElementById("codigo-2fa")?.value || "").trim();
  const msg = document.getElementById("msg");

  if (!email || !senha) {
    msg.textContent = "Preencha e-mail e senha.";
    return;
  }
  msg.textContent = "Validando credenciais...";

  try {
    const loginResp = await fetch(`${API_URL}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, senha }),
    });
    const loginData = await loginResp.json().catch(() => ({}));
    if (!loginResp.ok) {
      throw new Error(loginData.detail || "Login invalido");
    }
    if (loginData.requires_2fa_setup) {
      throw new Error("Configure seu 2FA primeiro abrindo o Painel Web (botao azul acima).");
    }
    if (!codigo || codigo.length < 6) {
      throw new Error("Informe o codigo 2FA de 6 digitos do seu autenticador.");
    }

    const verResp = await fetch(`${API_URL}/api/auth/2fa/verificar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pre_auth_token: loginData.pre_auth_token, codigo }),
    });
    const verData = await verResp.json().catch(() => ({}));
    if (!verResp.ok || !verData.access_token) {
      throw new Error(verData.detail || "Codigo 2FA invalido");
    }

    const meResp = await fetch(`${API_URL}/api/me`, {
      headers: { Authorization: `Bearer ${verData.access_token}` },
    });
    const meData = await meResp.json().catch(() => ({}));
    const org = (meData.organizacoes || [])[0];
    if (!org || !org.id) {
      throw new Error("Nenhuma agencia ativa vinculada a este usuario.");
    }
    const sessao = {
      access_token: verData.access_token,
      email,
      org_id: org.id,
      org_nome: org.nome || "Agencia",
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
  chrome.storage.local.get(["sonar_sessao"], async (res) => {
    const sessao = res.sonar_sessao;
    if (sessao && sessao.access_token) {
      try {
        await fetch(`${API_URL}/api/auth/logout`, {
          method: "POST",
          headers: { Authorization: `Bearer ${sessao.access_token}` },
        });
      } catch {}
    }
    chrome.storage.local.remove(["sonar_sessao"], () => atualizarTela(null));
  });
});
