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
  admin: "Administracao de Agencias e Usuarios",
};

let sessaoAtual = null;
let orgAtual = null;
let listaOrgs = [];
let ehSuperAdmin = false;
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

  const filtroTarefa =
    orgAtual.id === "todas"
      ? { event: "*", schema: "public", table: "fila_tarefas" }
      : { event: "*", schema: "public", table: "fila_tarefas", filter: `org_id=eq.${orgAtual.id}` };

  canalRealtime = sb
    .channel(`sonar-org-${orgAtual.id}`)
    .on("postgres_changes", filtroTarefa, () => carregarDadosOrganizacao())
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
    ehSuperAdmin = Boolean(me.super_admin);
    listaOrgs = me.organizacoes || [];
    document.getElementById("nav-admin").classList.toggle("hidden", !ehSuperAdmin);
    if (ehSuperAdmin) {
      document.getElementById("usuario-atual").textContent = `Gerente Geral: ${sessao.user.email}`;
      carregarAdminOrgs();
    }

    if (!listaOrgs.length) {
      orgAtual = null;
      document.getElementById("wrap-seletor-org").classList.add("hidden");
      document.getElementById("org-atual").textContent = "Organizacao: nenhuma";
      document.getElementById("card-criar-org").classList.toggle("hidden", !ehSuperAdmin);
      document.getElementById("status-worker-texto").textContent = ehSuperAdmin
        ? "Crie sua primeira agencia acima"
        : "Aguardando liberacao do gerente";
      return;
    }

    const wrapSel = document.getElementById("wrap-seletor-org");
    const sel = document.getElementById("seletor-org");
    if (ehSuperAdmin) {
      wrapSel.classList.remove("hidden");
      sel.innerHTML =
        `<option value="todas">Todas as agencias (todos os leads)</option>` +
        listaOrgs.map((o) => `<option value="${o.id}">${o.nome} (${o.plano})</option>`).join("");
      orgAtual = {
        id: "todas",
        nome: "Todas as agencias",
        plano: "gerente",
        modulos_ativos: ["rastreador", "influenciadoras"],
      };
      sel.value = "todas";
    } else {
      wrapSel.classList.add("hidden");
      orgAtual = listaOrgs[0];
    }

    document.getElementById("card-criar-org").classList.add("hidden");
    document.getElementById("org-atual").textContent = ehSuperAdmin
      ? `Visao: ${orgAtual.nome}`
      : `Org: ${orgAtual.nome} (${orgAtual.plano})`;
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

document.getElementById("seletor-org").addEventListener("change", async (e) => {
  const valor = e.target.value;
  if (valor === "todas") {
    orgAtual = {
      id: "todas",
      nome: "Todas as agencias",
      plano: "gerente",
      modulos_ativos: ["rastreador", "influenciadoras"],
    };
  } else {
    orgAtual = listaOrgs.find((o) => o.id === valor) || listaOrgs[0];
  }
  document.getElementById("org-atual").textContent = `Visao: ${orgAtual.nome}`;
  aplicarVisibilidadeModulos(orgAtual.modulos_ativos);
  await carregarDadosOrganizacao();
});

async function enfileirarTarefa(modulo, tipoTarefa) {
  const targetOrgId =
    orgAtual?.id === "todas" ? listaOrgs[0]?.id : orgAtual?.id;
  if (!targetOrgId) {
    alert("Crie sua agencia primeiro.");
    return;
  }
  try {
    await apiFetch("/api/tarefas", {
      method: "POST",
      body: JSON.stringify({ org_id: targetOrgId, modulo, tipo_tarefa: tipoTarefa, parametros: {} }),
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

async function carregarAdminOrgs() {
  if (!ehSuperAdmin) return;
  try {
    const data = await apiFetch("/api/admin/organizacoes");
    const orgs = data.organizacoes || [];
    const sel = document.getElementById("admin-user-org");
    sel.innerHTML = orgs
      .map((o) => `<option value="${o.id}">${o.nome} (${o.plano})</option>`)
      .join("");

    const tbody = document.getElementById("tabela-admin-orgs");
    if (!orgs.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="muted">Nenhuma agencia cadastrada.</td></tr>';
      return;
    }
    tbody.innerHTML = orgs
      .map(
        (o) => `
        <tr>
          <td>${o.nome}</td>
          <td>${o.plano}</td>
          <td>${(o.modulos_ativos || []).join(", ")}</td>
          <td><span class="badge ${o.ativo ? "concluida" : "erro"}">${o.ativo ? "Ativa" : "Bloqueada"}</span></td>
          <td>
            <button class="btn btn-secondary" onclick="alternarStatusOrg('${o.id}', ${!o.ativo})">
              ${o.ativo ? "Bloquear" : "Reativar"}
            </button>
          </td>
        </tr>`
      )
      .join("");
  } catch (err) {
    document.getElementById("admin-feedback").textContent = `Erro: ${err.message}`;
  }
}

async function alternarStatusOrg(orgId, novoAtivo) {
  try {
    await apiFetch(`/api/admin/organizacoes/${orgId}`, {
      method: "PATCH",
      body: JSON.stringify({ ativo: novoAtivo }),
    });
    await carregarAdminOrgs();
  } catch (err) {
    alert(`Erro ao atualizar agencia: ${err.message}`);
  }
}

window.alternarStatusOrg = alternarStatusOrg;

document.getElementById("form-admin-org").addEventListener("submit", async (e) => {
  e.preventDefault();
  const nome = document.getElementById("admin-org-nome").value.trim();
  const plano = document.getElementById("admin-org-plano").value;
  const modulos = [];
  if (document.getElementById("admin-mod-rastreador").checked) modulos.push("rastreador");
  if (document.getElementById("admin-mod-influ").checked) modulos.push("influenciadoras");
  try {
    await apiFetch("/api/organizacoes/inicial", {
      method: "POST",
      body: JSON.stringify({ nome, plano, modulos_ativos: modulos }),
    });
    document.getElementById("admin-org-nome").value = "";
    await carregarAdminOrgs();
  } catch (err) {
    alert(`Erro ao criar agencia: ${err.message}`);
  }
});

document.getElementById("form-admin-user").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = document.getElementById("admin-user-email").value.trim();
  const senha = document.getElementById("admin-user-senha").value;
  const org_id = document.getElementById("admin-user-org").value;
  const papel = document.getElementById("admin-user-papel").value;
  const fb = document.getElementById("admin-feedback");
  fb.textContent = "Criando usuario...";
  try {
    await apiFetch("/api/admin/usuarios", {
      method: "POST",
      body: JSON.stringify({ email, senha, org_id, papel }),
    });
    document.getElementById("admin-user-email").value = "";
    document.getElementById("admin-user-senha").value = "";
    fb.textContent = `Usuario ${email} criado e vinculado com sucesso!`;
  } catch (err) {
    fb.textContent = `Erro: ${err.message}`;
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
