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
let cachePerfis = [];
let cacheInflus = [];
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

window.selecionarAba = selecionarAba;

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

function renderizarMonitorAoVivo(lista) {
  const card = document.getElementById("card-live-exec");
  if (!card) return;
  const ativa = lista.find((t) => t.status === "em_execucao");
  if (!ativa) {
    card.classList.add("hidden");
    return;
  }

  card.classList.remove("hidden");
  const res = ativa.resultado || {};
  const pct = Number(ativa.progresso || 5);
  const perfilAtual = res.perfil_atual || "";
  const perfisVistos = Array.isArray(res.perfis_vistos) ? res.perfis_vistos : [];
  const eventos = Array.isArray(res.eventos) ? res.eventos : [];

  document.getElementById("live-titulo").textContent =
    `Ao vivo: #${ativa.id} (${ativa.modulo} / ${ativa.tipo_tarefa})`;
  document.getElementById("live-etapa").textContent =
    res.etapa_atual || ativa.log_resumo || "Processando...";
  document.getElementById("live-pct").textContent = `${pct}%`;
  document.getElementById("live-bar").style.width = `${Math.max(5, Math.min(100, pct))}%`;
  const btnCancelLive = document.getElementById("btn-cancelar-live");
  if (btnCancelLive) {
    btnCancelLive.onclick = () => cancelarTarefa(ativa.id);
  }

  const chipsEl = document.getElementById("live-chips");
  if (!perfisVistos.length) {
    chipsEl.innerHTML = '<span class="muted">Aguardando primeiro perfil...</span>';
  } else {
    chipsEl.innerHTML = perfisVistos
      .map(
        (u) =>
          `<a class="chip ${u === perfilAtual ? "atual" : ""}" href="https://instagram.com/${u}" target="_blank" rel="noopener">@${u}</a>`
      )
      .join("");
  }

  const feedEl = document.getElementById("live-eventos");
  if (!eventos.length) {
    feedEl.innerHTML = "<div>Iniciando motor de coleta...</div>";
  } else {
    feedEl.innerHTML = eventos
      .slice(-8)
      .map((ev) => `<div>&gt; ${ev}</div>`)
      .join("");
    feedEl.scrollTop = feedEl.scrollHeight;
  }
}

async function cancelarTarefa(tarefaId) {
  if (!orgAtual) return;
  try {
    await apiFetch(`/api/tarefas/${orgAtual.id}/${tarefaId}/cancelar`, {
      method: "POST",
    });
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao cancelar tarefa: ${err.message}`);
  }
}

window.cancelarTarefa = cancelarTarefa;

function renderizarTabelaTarefas(lista) {
  renderizarMonitorAoVivo(lista);
  const tbody = document.getElementById("tabela-tarefas");
  document.getElementById("kpi-tarefas").textContent = String(lista.length);
  if (!lista.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="muted">Nenhuma tarefa registrada ainda.</td></tr>';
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
        <td>
          ${
            t.status === "pendente" || t.status === "em_execucao"
              ? `<button class="btn btn-danger btn-sm" onclick="cancelarTarefa(${t.id})">Cancelar</button>`
              : "-"
          }
        </td>
      </tr>`
    )
    .join("");
}

function renderizarPerfis() {
  const busca = (document.getElementById("busca-perfis")?.value || "").trim().toLowerCase();
  const filtro = document.getElementById("filtro-perfis")?.value || "todos";

  const filtrados = cachePerfis.filter((p) => {
    if (filtro === "ativos" && !p.monitorar) return false;
    if (filtro === "pausados" && p.monitorar) return false;
    if (busca) {
      const alvo = `${p.username || ""} ${p.nome_marca || ""}`.toLowerCase();
      if (!alvo.includes(busca)) return false;
    }
    return true;
  });

  document.getElementById("contador-perfis").textContent = String(filtrados.length);
  document.getElementById("kpi-perfis").textContent = String(cachePerfis.length);

  const tbody = document.getElementById("tabela-perfis");
  if (!filtrados.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">Nenhum perfil encontrado com esse filtro.</td></tr>';
    return;
  }
  tbody.innerHTML = filtrados
    .slice(0, 150)
    .map(
      (p) => `
      <tr>
        <td><a href="https://instagram.com/${p.username}" target="_blank" rel="noopener" style="color: var(--text);">@${p.username}</a></td>
        <td>${p.nome_marca || "-"}</td>
        <td>${p.tipo}</td>
        <td><span class="badge ${p.monitorar ? "concluida" : "erro"}">${p.monitorar ? "Ativo" : "Pausado"}</span></td>
        <td>
          <button class="btn btn-secondary btn-sm" onclick="alternarPerfil(${p.id}, ${!p.monitorar})">
            ${p.monitorar ? "Pausar" : "Ativar"}
          </button>
        </td>
      </tr>`
    )
    .join("");
}

function obterInfluenciadorasFiltradas() {
  const busca = (document.getElementById("busca-influs")?.value || "").trim().toLowerCase();
  const filtro = document.getElementById("filtro-influs")?.value || "todos";
  const lista = cacheInflus.filter((i) => {
    if (filtro !== "todos" && i.status !== filtro) return false;
    if (filtro === "sugerida" && i.nota_ia == null && !busca) return false;
    if (busca) {
      const alvo = `${i.username || ""} ${i.nome || ""}`.toLowerCase();
      if (!alvo.includes(busca)) return false;
    }
    return true;
  });
  return lista.sort((a, b) => (b.nota_ia ?? -1) - (a.nota_ia ?? -1));
}

function renderizarInfluenciadoras() {
  const filtradas = obterInfluenciadorasFiltradas();

  document.getElementById("contador-influs").textContent = String(filtradas.length);
  document.getElementById("kpi-influ-total").textContent = String(cacheInflus.length);
  document.getElementById("kpi-influ-sugeridas").textContent = String(
    cacheInflus.filter((i) => i.status === "sugerida").length
  );

  const tbody = document.getElementById("tabela-influenciadoras");
  if (!filtradas.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">Nenhuma influenciadora encontrada com esse filtro.</td></tr>';
    return;
  }
  tbody.innerHTML = filtradas
    .slice(0, 150)
    .map(
      (i) => `
      <tr>
        <td>
          <strong>@${i.username}</strong>
          ${i.nome ? `<div class="muted">${i.nome}</div>` : ""}
          ${i.justificativa_ia ? `<div class="muted" style="max-width:320px;">${String(i.justificativa_ia).slice(0, 140)}</div>` : ""}
          ${i.motivo_descarte ? `<div class="muted" style="color: var(--danger);">Motivo: ${i.motivo_descarte}</div>` : ""}
        </td>
        <td>${i.seguidores ? Number(i.seguidores).toLocaleString("pt-BR") : "-"}</td>
        <td>${i.nota_ia ?? "-"}</td>
        <td><span class="badge ${i.status}">${i.status}</span></td>
        <td>
          <div class="actions">
            <a class="btn btn-secondary btn-sm" href="https://instagram.com/${i.username}" target="_blank" rel="noopener">IG</a>
            <button class="btn btn-ok btn-sm" onclick="decidirInfluenciadora(${i.id}, 'aprovada')">Aprovar</button>
            <button class="btn btn-sm" onclick="copiarEMarcarConvidada(${i.id})">${i.convite_sugerido ? "Convite + Convidar" : "Marcar Convidada"}</button>
            <button class="btn btn-danger btn-sm" onclick="decidirInfluenciadora(${i.id}, 'descartada')">Reprovar</button>
          </div>
        </td>
      </tr>`
    )
    .join("");
}

async function alternarPerfil(perfilId, monitorar) {
  if (!orgAtual) return;
  try {
    await apiFetch(`/api/perfis/${orgAtual.id}/${perfilId}`, {
      method: "PATCH",
      body: JSON.stringify({ monitorar }),
    });
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao atualizar perfil: ${err.message}`);
  }
}

async function decidirInfluenciadora(itemId, novoStatus) {
  if (!orgAtual) return;
  let motivo = null;
  if (novoStatus === "descartada") {
    motivo = prompt("Motivo do descarte (opcional, ajuda a treinar a IA):") || null;
  }
  try {
    await apiFetch(`/api/influenciadoras/${orgAtual.id}/${itemId}`, {
      method: "PATCH",
      body: JSON.stringify({ status: novoStatus, motivo_descarte: motivo }),
    });
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao atualizar influenciadora: ${err.message}`);
  }
}

async function copiarEMarcarConvidada(itemId) {
  const item = cacheInflus.find((x) => x.id === itemId);
  if (!item || !orgAtual) return;
  if (item.convite_sugerido) {
    try {
      await navigator.clipboard.writeText(item.convite_sugerido);
    } catch {}
  }
  await decidirInfluenciadora(itemId, "convidada");
  alert(
    item.convite_sugerido
      ? `Convite de @${item.username} copiado e status atualizado para CONVIDADA!`
      : `@${item.username} marcada como CONVIDADA!`
  );
}

function _baixarArquivo(nomeArquivo, conteudo, mime) {
  const blob = new Blob([conteudo], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = nomeArquivo;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function _csvCelula(val) {
  const s = String(val ?? "").replace(/\r?\n/g, " ").replace(/"/g, '""');
  return `"${s}"`;
}

function exportarInfluenciadorasCSV() {
  const lista = obterInfluenciadorasFiltradas();
  if (!lista.length) {
    alert("Nenhuma influenciadora no filtro atual para exportar.");
    return;
  }
  const cabecalho = [
    "Perfil",
    "Link Instagram",
    "Nome",
    "Seguidores",
    "Mediana Views",
    "Nota IA",
    "Status",
    "Motivo Reprovacao",
    "Justificativa IA",
    "Convite Pronto",
  ];
  const linhas = [cabecalho.map(_csvCelula).join(";")];
  for (const i of lista) {
    linhas.push(
      [
        `@${i.username}`,
        `https://instagram.com/${i.username}`,
        i.nome || "",
        i.seguidores ?? "",
        i.mediana_views ?? "",
        i.nota_ia ?? "",
        i.status || "",
        i.motivo_descarte || "",
        i.justificativa_ia || "",
        i.convite_sugerido || "",
      ]
        .map(_csvCelula)
        .join(";")
    );
  }
  const dataStr = new Date().toISOString().slice(0, 10);
  const filtro = document.getElementById("filtro-influs")?.value || "todos";
  _baixarArquivo(
    `sonar-ig-influenciadoras-${filtro}-${dataStr}.csv`,
    "\uFEFF" + linhas.join("\r\n"),
    "text/csv;charset=utf-8;"
  );
}

function exportarPerfisCSV() {
  if (!cachePerfis.length) {
    alert("Nenhum perfil para exportar.");
    return;
  }
  const cabecalho = ["Perfil", "Link Instagram", "Marca", "Tipo", "Monitorar"];
  const linhas = [cabecalho.map(_csvCelula).join(";")];
  for (const p of cachePerfis) {
    linhas.push(
      [
        `@${p.username}`,
        `https://instagram.com/${p.username}`,
        p.nome_marca || "",
        p.tipo || "",
        p.monitorar ? "SIM" : "NAO",
      ]
        .map(_csvCelula)
        .join(";")
    );
  }
  const dataStr = new Date().toISOString().slice(0, 10);
  _baixarArquivo(
    `sonar-ig-perfis-rastreador-${dataStr}.csv`,
    "\uFEFF" + linhas.join("\r\n"),
    "text/csv;charset=utf-8;"
  );
}

function exportarRelatorioResumo() {
  const dataStr = new Date().toLocaleString("pt-BR");
  const cont = { sugerida: 0, aprovada: 0, convidada: 0, visitou: 0, descartada: 0 };
  for (const i of cacheInflus) {
    if (cont[i.status] !== undefined) cont[i.status] += 1;
  }
  const top = [...cacheInflus]
    .filter((i) => i.nota_ia != null)
    .sort((a, b) => (b.nota_ia || 0) - (a.nota_ia || 0))
    .slice(0, 15);

  const linhas = [
    `# Relatorio Sonar IG (${dataStr})`,
    `Agencia/Visao: ${orgAtual?.nome || "Todas"}`,
    "",
    "## Resumo Geral",
    `- Perfis no Rastreador IG: ${cachePerfis.length} (${cachePerfis.filter((p) => p.monitorar).length} ativos)`,
    `- Total na base de Influenciadoras: ${cacheInflus.length}`,
    `  - Sugeridas (aguardando avaliacao): ${cont.sugerida}`,
    `  - Aprovadas: ${cont.aprovada}`,
    `  - Convidadas: ${cont.convidada}`,
    `  - Referencia / Visitou: ${cont.visitou}`,
    `  - Reprovadas / Descartadas: ${cont.descartada}`,
    "",
    "## Top 15 Influenciadoras por Nota IA",
    ...top.map(
      (i) =>
        `- @${i.username} | Nota: ${i.nota_ia} | Seguidores: ${i.seguidores ?? "-"} | Status: ${i.status}`
    ),
  ];
  const arqData = new Date().toISOString().slice(0, 10);
  _baixarArquivo(
    `sonar-ig-relatorio-${arqData}.md`,
    linhas.join("\n"),
    "text/markdown;charset=utf-8;"
  );
}

window.alternarPerfil = alternarPerfil;
window.decidirInfluenciadora = decidirInfluenciadora;
window.copiarEMarcarConvidada = copiarEMarcarConvidada;
window.exportarInfluenciadorasCSV = exportarInfluenciadorasCSV;
window.exportarPerfisCSV = exportarPerfisCSV;
window.exportarRelatorioResumo = exportarRelatorioResumo;

async function carregarDadosOrganizacao() {
  if (!orgAtual) return;
  try {
    const [fila, perfis, influs] = await Promise.all([
      apiFetch(`/api/tarefas/${orgAtual.id}`),
      apiFetch(`/api/perfis/${orgAtual.id}`),
      apiFetch(`/api/influenciadoras/${orgAtual.id}`),
    ]);
    cachePerfis = perfis.perfis || [];
    cacheInflus = influs.influenciadoras || [];
    renderizarTabelaTarefas(fila.tarefas || []);
    renderizarPerfis();
    renderizarInfluenciadoras();

    const dot = document.getElementById("status-worker-dot");
    const texto = document.getElementById("status-worker-texto");
    const workerAtivo = (fila.workers || []).find((w) => w.status === "online" || w.status === "ocupado");
    if (workerAtivo) {
      dot.classList.remove("offline");
      texto.textContent = `Worker ${workerAtivo.nome_maquina}: ${workerAtivo.status}`;
    } else {
      dot.classList.add("offline");
      texto.textContent = "Backend online (aguardando Worker)";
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
    }, 4000);
  } catch (err) {
    document.getElementById("status-worker-texto").textContent = "Conectando ao servidor...";
    setTimeout(() => {
      if (sessaoAtual && !orgAtual) {
        inicializarAppLogado(sessaoAtual);
      }
    }, 2000);
  }
}

async function enfileirarTarefa(modulo, tipoTarefa, parametros = {}) {
  const targetOrgId =
    orgAtual?.id === "todas" ? listaOrgs[0]?.id : orgAtual?.id;
  if (!targetOrgId) {
    alert("Crie sua agencia primeiro.");
    return;
  }
  try {
    await apiFetch("/api/tarefas", {
      method: "POST",
      body: JSON.stringify({ org_id: targetOrgId, modulo, tipo_tarefa: tipoTarefa, parametros }),
    });
    await carregarDadosOrganizacao();
    selecionarAba("workers");
  } catch (err) {
    alert(`Erro ao criar tarefa: ${err.message}`);
  }
}

window.enfileirarTarefa = enfileirarTarefa;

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

document.getElementById("busca-perfis").addEventListener("input", renderizarPerfis);
document.getElementById("filtro-perfis").addEventListener("change", renderizarPerfis);
document.getElementById("busca-influs").addEventListener("input", renderizarInfluenciadoras);
document.getElementById("filtro-influs").addEventListener("change", renderizarInfluenciadoras);

document.getElementById("form-busca-custom").addEventListener("submit", async (e) => {
  e.preventDefault();
  await enfileirarTarefa("influenciadoras", "busca_personalizada", {
    modo: document.getElementById("influ-modo").value,
    quantidade: Number(document.getElementById("influ-qtd").value || 10),
    max_perfis: Number(document.getElementById("influ-max").value || 10),
    sem_ia: document.getElementById("influ-sem-ia").checked,
    ignorar_horario: document.getElementById("influ-ignorar-horario").checked,
  });
});

document.getElementById("form-avaliar-lista").addEventListener("submit", async (e) => {
  e.preventDefault();
  const lista = document.getElementById("influ-lista-arrobas").value.trim();
  if (!lista) {
    alert("Cole pelo menos um @ ou link.");
    return;
  }
  await enfileirarTarefa("influenciadoras", "avaliar_candidatas", {
    lista,
    ignorar_horario: document.getElementById("influ-lista-horario").checked,
  });
});

document.getElementById("form-ensinar-ia").addEventListener("submit", async (e) => {
  e.preventDefault();
  const boas = document.getElementById("ia-boas").value.trim();
  const ruins = document.getElementById("ia-ruins").value.trim();
  const obs = document.getElementById("ia-obs").value.trim();
  const melhoria = document.getElementById("ia-melhoria").value.trim();
  if (!boas && !ruins && !melhoria) {
    alert("Informe pelo menos uma referencia boa, ruim ou regra nova.");
    return;
  }
  await enfileirarTarefa("influenciadoras", "ensinar_referencias", { boas, ruins, obs, melhoria });
});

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
            <button class="btn btn-secondary btn-sm" onclick="alternarStatusOrg('${o.id}', ${!o.ativo})">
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
  const targetOrgId = orgAtual?.id === "todas" ? listaOrgs[0]?.id : orgAtual?.id;
  if (!targetOrgId) return;
  const username = document.getElementById("input-perfil-user").value.trim();
  const nomeMarca = document.getElementById("input-perfil-marca").value.trim();
  const tipo = document.getElementById("input-perfil-tipo").value;
  try {
    await apiFetch(`/api/perfis/${targetOrgId}`, {
      method: "POST",
      body: JSON.stringify({ username, nome_marca: nomeMarca || null, tipo }),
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
