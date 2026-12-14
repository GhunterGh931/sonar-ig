const config = window.SONAR_CONFIG || {};
const sb = window.supabase.createClient(
  config.SUPABASE_URL,
  config.SUPABASE_PUBLISHABLE_KEY || config.SUPABASE_ANON_KEY
);

const titulos = {
  "visao-geral": "Visao Geral",
  rastreador: "Rastreador IG",
  influenciadoras: "Influenciadoras",
  workers: "Workers e Fila",
};

let sessaoAtual = null;
let orgAtual = null;
let canalRealtime = null;
let intervaloAtualizacao = null;

function selecionarAba(tabId) {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabId);
  });
  document.querySelectorAll(".tab-content").forEach((sec) => {
    sec.classList.toggle("hidden", sec.id !== `tab-${tabId}`);
  });
  document.getElementById("titulo-pagina").textContent = titulos[tabId] || "Sonar IG";
}

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => selecionarAba(btn.dataset.tab));
});

async function apiFetch(caminho, opcoes = {}) {
  const token = sessaoAtual?.access_token;
  const headers = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(opcoes.headers || {}),
  };
  const resp = await fetch(`${config.API_URL}${caminho}`, { ...opcoes, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Erro HTTP ${resp.status}`);
  }
  return data;
}

function aplicarVisibilidadeModulos(modulosAtivos) {
  const ativos = new Set(modulosAtivos || []);
  document.querySelectorAll("[data-modulo]").forEach((el) => {
    el.classList.toggle("hidden", !ativos.has(el.dataset.modulo));
  });
  document.querySelectorAll("[data-modulo-card]").forEach((el) => {
    el.classList.toggle("hidden", !ativos.has(el.dataset.moduloCard));
  });
}

function renderizarTabelaTarefas(lista) {
  const tbody = document.getElementById("tabela-tarefas");
  if (!lista.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">Nenhuma tarefa registrada ainda.</td></tr>';
    return;
  }
  tbody.innerHTML = lista
    .map(
      (t) => `
      <tr>
        <td>#${t.id}</td>
        <td>${t.modulo}</td>
        <td>${t.tipo_tarefa}</td>
        <td><span class="badge ${t.status}">${t.status}</span></td>
        <td class="muted">${t.log_resumo || "Aguardando worker"}</td>
      </tr>`
    )
    .join("");
}

function renderizarPerfis(lista) {
  const tbody = document.getElementById("tabela-perfis");
  if (!lista.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="muted">Nenhum perfil cadastrado ainda.</td></tr>';
    return;
  }
  tbody.innerHTML = lista
    .map(
      (p) => `
      <tr>
        <td>@${p.username}</td>
        <td>${p.nome_marca || "-"}</td>
        <td>${p.tipo}</td>
        <td>${p.monitorar ? "Sim" : "Nao"}</td>
      </tr>`
    )
    .join("");
}

function renderizarInfluenciadoras(lista) {
  const tbody = document.getElementById("tabela-influenciadoras");
  if (!lista.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="muted">Nenhuma influenciadora registrada ainda.</td></tr>';
    return;
  }
  tbody.innerHTML = lista
    .map(
      (i) => `
      <tr>
        <td>@${i.username}</td>
        <td>${i.seguidores ?? "-"}</td>
        <td>${i.nota_ia ?? "-"}</td>
        <td><span class="badge ${i.status}">${i.status}</span></td>
      </tr>`
    )
    .join("");
}

async function carregarDadosOrganizacao() {
  if (!orgAtual) return;
  try {
    const [fila, perfis, influs] = await Promise.all([
      apiFetch(`/api/tarefas/${orgAtual.id}`),
      apiFetch(`/api/perfis/${orgAtual.id}`),
      apiFetch(`/api/influenciadoras/${orgAtual.id}`),
    ]);
    renderizarTabelaTarefas(fila.tarefas || []);
    renderizarPerfis(perfis.perfis || []);
    renderizarInfluenciadoras(influs.influenciadoras || []);

    const dot = document.getElementById("status-worker-dot");
    const texto = document.getElementById("status-worker-texto");
    const workerAtivo = (fila.workers || []).find((w) => w.status === "online" || w.status === "ocupado");
    if (workerAtivo) {
      dot.classList.remove("offline");
      texto.textContent = `Worker ${workerAtivo.nome_maquina}: ${workerAtivo.status}`;
    } else {
      dot.classList.add("offline");
      texto.textContent = "Backend conectado (aguardando Worker)";
    }
  } catch (err) {
    document.getElementById("status-worker-texto").textContent = `Erro API: ${err.message}`;
  }
}

function iniciarRealtime() {
  if (canalRealtime) {
    sb.removeChannel(canalRealtime);
  }
  if (!orgAtual) return;

  canalRealtime = sb
    .channel(`sonar-org-${orgAtual.id}`)
    .on(
      "postgres_changes",
      { event: "*", schema: "public", table: "fila_tarefas", filter: `org_id=eq.${orgAtual.id}` },
      () => carregarDadosOrganizacao()
    )
    .on(
      "postgres_changes",
      { event: "*", schema: "public", table: "workers_status" },
      () => carregarDadosOrganizacao()
    )
    .subscribe();
}

async function inicializarAppLogado(sessao) {
  sessaoAtual = sessao;
  document.getElementById("tela-auth").classList.add("hidden");
  document.getElementById("tela-app").classList.remove("hidden");
  document.getElementById("usuario-atual").textContent = `Usuario: ${sessao.user.email}`;

  try {
    const me = await apiFetch("/api/me");
    const orgs = me.organizacoes || [];
    if (!orgs.length) {
      orgAtual = null;
      document.getElementById("org-atual").textContent = "Organizacao: nenhuma";
      document.getElementById("card-criar-org").classList.remove("hidden");
      document.getElementById("status-worker-texto").textContent = "Crie sua organizacao acima";
      return;
    }

    orgAtual = orgs[0];
    document.getElementById("card-criar-org").classList.add("hidden");
    document.getElementById("org-atual").textContent = `Org: ${orgAtual.nome} (${orgAtual.plano})`;
    aplicarVisibilidadeModulos(orgAtual.modulos_ativos);
    await carregarDadosOrganizacao();
    iniciarRealtime();
    if (intervaloAtualizacao) clearInterval(intervaloAtualizacao);
    intervaloAtualizacao = setInterval(() => {
      if (sessaoAtual && orgAtual) carregarDadosOrganizacao();
    }, 5000);
  } catch (err) {
    document.getElementById("status-worker-texto").textContent = "Conectando ao servidor...";
    setTimeout(() => {
      if (sessaoAtual && !orgAtual) {
        inicializarAppLogado(sessaoAtual);
      }
    }, 2000);
  }
}

async function enfileirarTarefa(modulo, tipoTarefa) {
  if (!orgAtual) {
    alert("Crie sua organizacao primeiro.");
    return;
  }
  try {
    await apiFetch("/api/tarefas", {
      method: "POST",
      body: JSON.stringify({ org_id: orgAtual.id, modulo, tipo_tarefa: tipoTarefa, parametros: {} }),
    });
    await carregarDadosOrganizacao();
    selecionarAba("workers");
  } catch (err) {
    alert(`Erro ao criar tarefa: ${err.message}`);
  }
}

window.enfileirarTarefa = enfileirarTarefa;

document.getElementById("form-auth").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = document.getElementById("auth-email").value.trim();
  const password = document.getElementById("auth-senha").value;
  const feedback = document.getElementById("auth-feedback");
  feedback.textContent = "Entrando...";

  const { data, error } = await sb.auth.signInWithPassword({ email, password });
  if (error) {
    feedback.textContent = `Erro: ${error.message}`;
    return;
  }
  feedback.textContent = "";
  await inicializarAppLogado(data.session);
});

document.getElementById("btn-cadastrar").addEventListener("click", async () => {
  const email = document.getElementById("auth-email").value.trim();
  const password = document.getElementById("auth-senha").value;
  const feedback = document.getElementById("auth-feedback");
  if (!email || password.length < 6) {
    feedback.textContent = "Preencha e-mail e senha (minimo 6 caracteres).";
    return;
  }
  feedback.textContent = "Criando conta...";
  const { data, error } = await sb.auth.signUp({ email, password });
  if (error) {
    feedback.textContent = `Erro: ${error.message}`;
    return;
  }
  if (data.session) {
    await inicializarAppLogado(data.session);
  } else {
    feedback.textContent = "Conta criada! Confira seu e-mail para confirmar e depois clique em Entrar.";
  }
});

document.getElementById("btn-sair").addEventListener("click", async () => {
  await sb.auth.signOut();
  sessaoAtual = null;
  orgAtual = null;
  document.getElementById("tela-app").classList.add("hidden");
  document.getElementById("tela-auth").classList.remove("hidden");
});

document.getElementById("form-criar-org").addEventListener("submit", async (e) => {
  e.preventDefault();
  const nome = document.getElementById("input-nome-org").value.trim();
  try {
    await apiFetch("/api/organizacoes/inicial", {
      method: "POST",
      body: JSON.stringify({ nome }),
    });
    await inicializarAppLogado(sessaoAtual);
  } catch (err) {
    alert(`Erro ao criar organizacao: ${err.message}`);
  }
});

document.getElementById("form-add-perfil").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!orgAtual) return;
  const username = document.getElementById("input-perfil-user").value.trim();
  const nomeMarca = document.getElementById("input-perfil-marca").value.trim();
  try {
    await apiFetch(`/api/perfis/${orgAtual.id}`, {
      method: "POST",
      body: JSON.stringify({ username, nome_marca: nomeMarca || null, tipo: "marca" }),
    });
    document.getElementById("input-perfil-user").value = "";
    document.getElementById("input-perfil-marca").value = "";
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao salvar perfil: ${err.message}`);
  }
});

(async () => {
  const { data } = await sb.auth.getSession();
  if (data?.session) {
    await inicializarAppLogado(data.session);
  }
})();
