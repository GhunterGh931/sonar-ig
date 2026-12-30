const config = window.SONAR_CONFIG || {};
const CHAVE_SESSAO = "sonar_ig_sessao_v2";

function esc(valor) {
  return String(valor ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escUser(valor) {
  return String(valor ?? "").replace(/[^a-zA-Z0-9._]/g, "");
}

const titulos = {
  "visao-geral": "Visao Geral",
  rastreador: "Rastreador IG",
  influenciadoras: "Influenciadoras",
  convites: "Envio de Convites (Meta 50/dia)",
  workers: "Workers e Fila",
  admin: "Administracao de Agencias e Usuarios",
};

let sessaoAtual = null;
let preAuthAtual = null;
let orgAtual = null;
let listaOrgs = [];
let cachePerfis = [];
let cacheInflus = [];
let ehSuperAdmin = false;
let intervaloAtualizacao = null;

let cacheTarefas = [];

function obterOrgEscrita(item = null) {
  if (item && item.org_id && item.org_id !== "todas") {
    return item.org_id;
  }
  if (orgAtual && orgAtual.id && orgAtual.id !== "todas") {
    return orgAtual.id;
  }
  return listaOrgs[0]?.id || null;
}

function salvarSessaoLocal(sessao) {
  try {
    if (sessao) {
      localStorage.setItem(CHAVE_SESSAO, JSON.stringify(sessao));
    } else {
      localStorage.removeItem(CHAVE_SESSAO);
    }
  } catch {}
}

function carregarSessaoLocal() {
  try {
    const raw = localStorage.getItem(CHAVE_SESSAO);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function encerrarSessaoUI(mensagem = "") {
  salvarSessaoLocal(null);
  sessaoAtual = null;
  preAuthAtual = null;
  orgAtual = null;
  if (intervaloAtualizacao) {
    clearInterval(intervaloAtualizacao);
    intervaloAtualizacao = null;
  }
  document.getElementById("tela-app").classList.add("hidden");
  document.getElementById("tela-auth").classList.remove("hidden");
  voltarParaEtapaSenha();
  if (mensagem) {
    document.getElementById("auth-feedback").textContent = mensagem;
  }
}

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
  if (btn.dataset.tab) {
    btn.addEventListener("click", () => selecionarAba(btn.dataset.tab));
  }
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
  if (resp.status === 401 && !caminho.startsWith("/api/auth/")) {
    encerrarSessaoUI("Sua sessao expirou. Entre novamente com senha e 2FA.");
    throw new Error(data.detail || "Sessao expirada.");
  }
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
      .map((u) => {
        const uSafe = escUser(u);
        return `<a class="chip ${u === perfilAtual ? "atual" : ""}" href="https://instagram.com/${uSafe}" target="_blank" rel="noopener">@${esc(uSafe)}</a>`;
      })
      .join("");
  }

  const feedEl = document.getElementById("live-eventos");
  if (!eventos.length) {
    feedEl.innerHTML = "<div>Iniciando motor de coleta...</div>";
  } else {
    feedEl.innerHTML = eventos
      .slice(-8)
      .map((ev) => `<div>&gt; ${esc(ev)}</div>`)
      .join("");
    feedEl.scrollTop = feedEl.scrollHeight;
  }
}

async function cancelarTarefa(tarefaId) {
  if (!orgAtual) return;
  const alvo = cacheTarefas.find((t) => Number(t.id) === Number(tarefaId));
  const targetOrg = obterOrgEscrita(alvo);
  if (!targetOrg) return;
  try {
    await apiFetch(`/api/tarefas/${targetOrg}/${tarefaId}/cancelar`, {
      method: "POST",
    });
    await carregarConfigConviteNuvem();
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao cancelar tarefa: ${err.message}`);
  }
}

window.cancelarTarefa = cancelarTarefa;

function renderizarTabelaTarefas(lista) {
  cacheTarefas = lista;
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
        <td>#${Number(t.id) || 0}</td>
        <td>${esc(t.modulo)}</td>
        <td>${esc(t.tipo_tarefa)}</td>
        <td><span class="badge ${esc(t.status)}">${esc(t.status)}</span></td>
        <td class="muted">${esc(t.log_resumo || "Aguardando worker")}</td>
        <td>
          ${
            t.status === "pendente" || t.status === "em_execucao"
              ? `<button class="btn btn-danger btn-sm" onclick="cancelarTarefa(${Number(t.id)})">Cancelar</button>`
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
  const filtroTipo = document.getElementById("filtro-perfis-tipo")?.value || "todos";

  const filtrados = cachePerfis.filter((p) => {
    if (filtro === "ativos" && !p.monitorar) return false;
    if (filtro === "pausados" && p.monitorar) return false;
    if (filtroTipo !== "todos" && p.tipo !== filtroTipo) return false;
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
    .map((p) => {
      const uSafe = escUser(p.username);
      const pid = Number(p.id);
      return `
      <tr>
        <td><a href="https://instagram.com/${uSafe}" target="_blank" rel="noopener" style="color: var(--text);">@${esc(uSafe)}</a></td>
        <td>${esc(p.nome_marca || "-")}</td>
        <td>${esc(p.tipo)}</td>
        <td><span class="badge ${p.monitorar ? "concluida" : "erro"}">${p.monitorar ? "Ativo" : "Pausado"}</span></td>
        <td>
          <div class="actions">
            <a class="btn btn-secondary btn-sm" href="https://instagram.com/${uSafe}" target="_blank" rel="noopener">IG</a>
            <button type="button" class="btn btn-secondary btn-sm" onclick="copiarTextoRapido('@${uSafe}')">Copiar @</button>
            <button type="button" class="btn btn-sm" onclick="abrirModalEditarPerfil(${pid})">Editar</button>
            <button type="button" class="btn btn-secondary btn-sm" onclick="alternarPerfil(${pid}, ${!p.monitorar})">
              ${p.monitorar ? "Pausar" : "Ativar"}
            </button>
            <button type="button" class="btn btn-danger btn-sm" onclick="removerPerfil(${pid}, '${uSafe}')">Remover</button>
          </div>
        </td>
      </tr>`;
    })
    .join("");
}

function obterInfluenciadorasFiltradas() {
  const busca = (document.getElementById("busca-influs")?.value || "").trim().toLowerCase();
  const filtro = document.getElementById("filtro-influs")?.value || "todos";
  const lista = cacheInflus.filter((i) => {
    if (filtro === "chamadas") {
      if (i.status !== "convidada" && i.status !== "visitou") return false;
    } else if (filtro !== "todos" && i.status !== filtro) {
      return false;
    }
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
  const totalChamadas = cacheInflus.filter(
    (i) => i.status === "convidada" || i.status === "visitou"
  ).length;

  document.getElementById("contador-influs").textContent = String(filtradas.length);
  document.getElementById("kpi-influ-total").textContent = String(cacheInflus.length);
  document.getElementById("kpi-influ-sugeridas").textContent = String(
    cacheInflus.filter((i) => i.status === "sugerida").length
  );
  const kpiChamadas = document.getElementById("kpi-influ-chamadas");
  if (kpiChamadas) kpiChamadas.textContent = String(totalChamadas);
  const badgeChamadas = document.getElementById("badge-qtd-chamadas");
  if (badgeChamadas) badgeChamadas.textContent = String(totalChamadas);

  const tbody = document.getElementById("tabela-influenciadoras");
  if (!filtradas.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="muted">Nenhuma influenciadora encontrada com esse filtro.</td></tr>';
    return;
  }
  tbody.innerHTML = filtradas
    .slice(0, 500)
    .map((i) => {
      const uSafe = escUser(i.username);
      const iid = Number(i.id);
      return `
      <tr>
        <td>
          <strong>@${esc(uSafe)}</strong>
          ${i.nome ? `<div class="muted">${esc(i.nome)}</div>` : ""}
          ${i.justificativa_ia ? `<div class="muted" style="max-width:320px;">${esc(String(i.justificativa_ia).slice(0, 140))}</div>` : ""}
          ${i.motivo_descarte ? `<div class="muted" style="color: var(--danger);">Motivo: ${esc(i.motivo_descarte)}</div>` : ""}
        </td>
        <td>${i.seguidores ? Number(i.seguidores).toLocaleString("pt-BR") : "-"}</td>
        <td>${i.nota_ia != null ? Number(i.nota_ia) : "-"}</td>
        <td><span class="badge ${esc(i.status)}">${esc(i.status)}</span></td>
        <td>
          <div class="actions">
            <a class="btn btn-secondary btn-sm" href="https://instagram.com/${uSafe}" target="_blank" rel="noopener">IG</a>
            <button class="btn btn-ok btn-sm" onclick="decidirInfluenciadora(${iid}, 'aprovada')">Aprovar</button>
            <button class="btn btn-sm" onclick="copiarEMarcarConvidada(${iid})">${i.convite_sugerido ? "Convite + Convidar" : "Marcar Convidada"}</button>
            <button class="btn btn-danger btn-sm" onclick="decidirInfluenciadora(${iid}, 'descartada')">Reprovar</button>
          </div>
        </td>
      </tr>`;
    })
    .join("");
}

async function alternarPerfil(perfilId, monitorar) {
  if (!orgAtual) return;
  const perfil = cachePerfis.find((p) => Number(p.id) === Number(perfilId));
  const targetOrg = obterOrgEscrita(perfil);
  if (!targetOrg) return;
  try {
    await apiFetch(`/api/perfis/${targetOrg}/${perfilId}`, {
      method: "PATCH",
      body: JSON.stringify({ monitorar }),
    });
    await carregarConfigConviteNuvem();
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao atualizar perfil: ${err.message}`);
  }
}

function abrirModalEditarPerfil(perfilId) {
  const perfil = cachePerfis.find((p) => p.id === perfilId);
  if (!perfil) return;
  document.getElementById("edit-perfil-id").value = String(perfil.id);
  document.getElementById("edit-perfil-user").value = perfil.username || "";
  document.getElementById("edit-perfil-marca").value = perfil.nome_marca || "";
  document.getElementById("edit-perfil-tipo").value = perfil.tipo || "marca";
  document.getElementById("edit-perfil-monitorar").checked = Boolean(perfil.monitorar);
  document.getElementById("modal-editar-perfil").classList.remove("hidden");
}

function fecharModalEditarPerfil() {
  document.getElementById("modal-editar-perfil")?.classList.add("hidden");
}

async function removerPerfil(perfilId, username) {
  if (!orgAtual) return;
  const perfil = cachePerfis.find((p) => Number(p.id) === Number(perfilId));
  const targetOrg = obterOrgEscrita(perfil);
  if (!targetOrg) return;
  if (!confirm(`Remover @${username} da lista de clientes/perfis?`)) return;
  try {
    await apiFetch(`/api/perfis/${targetOrg}/${perfilId}`, {
      method: "DELETE",
    });
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao remover perfil: ${err.message}`);
  }
}

function copiarTextoRapido(txt) {
  navigator.clipboard?.writeText(txt).catch(() => {});
}

function abrirInfluenciadorasChamadas() {
  selecionarAba("influenciadoras");
  const sel = document.getElementById("filtro-influs");
  if (sel) sel.value = "chamadas";
  renderizarInfluenciadoras();
  document.getElementById("card-base-influs")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

function filtrarChamadasDireto() {
  const sel = document.getElementById("filtro-influs");
  if (sel) sel.value = "chamadas";
  renderizarInfluenciadoras();
}

function abrirClientesCarrossel() {
  selecionarAba("rastreador");
  document.getElementById("card-clientes-perfis")?.scrollIntoView({ behavior: "smooth", block: "start" });
}

window.abrirModalEditarPerfil = abrirModalEditarPerfil;
window.fecharModalEditarPerfil = fecharModalEditarPerfil;
window.removerPerfil = removerPerfil;
window.copiarTextoRapido = copiarTextoRapido;
window.abrirInfluenciadorasChamadas = abrirInfluenciadorasChamadas;
window.filtrarChamadasDireto = filtrarChamadasDireto;
window.abrirClientesCarrossel = abrirClientesCarrossel;

async function decidirInfluenciadora(itemId, novoStatus) {
  if (!orgAtual) return;
  const item = cacheInflus.find((x) => Number(x.id) === Number(itemId));
  const targetOrg = obterOrgEscrita(item);
  if (!targetOrg) return;
  let motivo = null;
  if (novoStatus === "descartada") {
    motivo = prompt("Motivo do descarte (opcional, ajuda a treinar a IA):") || null;
  }
  try {
    await apiFetch(`/api/influenciadoras/${targetOrg}/${itemId}`, {
      method: "PATCH",
      body: JSON.stringify({ status: novoStatus, motivo_descarte: motivo }),
    });
    await carregarConfigConviteNuvem();
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao atualizar influenciadora: ${err.message}`);
  }
}

function formatarParagrafosConvite(texto) {
  let s = String(texto || "").replace(/\r\n/g, "\n").trim();
  if (!s) return "";
  if (!s.includes("\n")) {
    s = s
      .replace(/(Tudo b[aã]o\?[^\n]*?|Tudo bem\?[^\n]*?)\s+(Somos|Aqui|Falo)/gi, "$1\n\n$2")
      .replace(/(parceria com voc[eê]!|propor uma parceria[^\n]*?!)\s+/gi, "$1\n\n")
      .replace(/\s+(Queremos te convidar|Adorar[ií]amos te receber)/gi, "\n\n$1")
      .replace(/\s+(Oferecemos|Disponibilizamos|Para a visita)/gi, "\n\n$1")
      .replace(/\s+(Se tiver interesse|Se curtiu|Caso tenha interesse|Se fizer sentido)/gi, "\n\n$1");
  }
  const blocos = s
    .split(/\n+/)
    .map((b) => b.trim())
    .filter(Boolean)
    .map((b, idx) => {
      if (idx === 0 && !b.includes("☕") && !b.includes("🤎")) {
        return `${b} ☕🤎`;
      }
      if (/byd|natal/i.test(b) && !b.includes("🎄") && !b.includes("🚗")) {
        return `${b} 🎄🚗`;
      }
      return b;
    });
  return blocos.join("\n\n");
}

const MENSAGEM_ORIGINAL_CONVITE = [
  "Oi! Tudo bão? ☕🤎",
  "Somos da equipe {marca}! Gostamos muito do seu perfil e adoraríamos propor uma parceria com você!",
  "Queremos te convidar para visitar uma de nossas unidades e produzir um vídeo mostrando sua experiência, o ambiente e os sabores que experimentar, além de apresentar {oferta}",
  "Oferecemos um voucher de {voucher} para consumir durante a visita, em troca da produção e publicação do vídeo em collab com nosso perfil.",
  "Se tiver interesse, entre em contato com a gente pelo WhatsApp: {whatsapp}.",
].join("\n\n");

function textoParaClipboardInstagram(texto) {
  return formatarParagrafosConvite(texto).replace(/\n\n/g, "\n\u200B\n");
}

async function copiarEMarcarConvidada(itemId) {
  const item = cacheInflus.find((x) => x.id === itemId);
  if (!item || !orgAtual) return;
  const texto = textoParaClipboardInstagram(gerarMensagemVariada(item));
  try {
    await navigator.clipboard.writeText(texto);
  } catch {}
  window.open(`https://ig.me/m/${escUser(item.username)}`, "_blank", "noopener");
  await decidirInfluenciadora(itemId, "convidada");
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
  let s = String(val ?? "").replace(/\r?\n/g, " ");
  const ini = s.trimStart();
  if (ini && /^[=+\-@]/.test(ini)) {
    s = `'${s}`;
  }
  return `"${s.replace(/"/g, '""')}"`;
}

const COLUNAS_EXPORT_INFLU = [
  { id: "username", rotulo: "@Perfil", padrao: true, fn: (i) => `@${escUser(i.username)}` },
  { id: "link", rotulo: "Link Instagram", padrao: true, fn: (i) => `https://instagram.com/${escUser(i.username)}` },
  { id: "nome", rotulo: "Nome", padrao: true, fn: (i) => i.nome || "" },
  { id: "seguidores", rotulo: "Seguidores", padrao: true, fn: (i) => i.seguidores ?? "" },
  { id: "mediana_views", rotulo: "Mediana Views", padrao: true, fn: (i) => i.mediana_views ?? "" },
  { id: "nota_ia", rotulo: "Nota IA", padrao: true, fn: (i) => i.nota_ia ?? "" },
  { id: "status", rotulo: "Status", padrao: true, fn: (i) => i.status || "" },
  { id: "motivo", rotulo: "Motivo Reprovacao", padrao: false, fn: (i) => i.motivo_descarte || "" },
  { id: "justificativa", rotulo: "Justificativa IA", padrao: true, fn: (i) => i.justificativa_ia || "" },
  { id: "convite", rotulo: "Convite Pronto", padrao: false, fn: (i) => i.convite_sugerido || "" },
];

const COLUNAS_EXPORT_PERFIS = [
  { id: "username", rotulo: "@Perfil", padrao: true, fn: (p) => `@${escUser(p.username)}` },
  { id: "link", rotulo: "Link Instagram", padrao: true, fn: (p) => `https://instagram.com/${escUser(p.username)}` },
  { id: "nome_marca", rotulo: "Marca", padrao: true, fn: (p) => p.nome_marca || "" },
  { id: "tipo", rotulo: "Tipo", padrao: true, fn: (p) => p.tipo || "" },
  { id: "monitorar", rotulo: "Monitorar", padrao: true, fn: (p) => (p.monitorar ? "SIM" : "NAO") },
];

let exportTipoAtual = "influenciadoras";
let exportDesmarcados = new Set();

function abrirModalExportacao(tipo) {
  exportTipoAtual = tipo;
  exportDesmarcados = new Set();
  document.getElementById("exp-busca-perfil").value = "";
  document.getElementById("exp-nota-min").value = "0";

  const ehInflu = tipo === "influenciadoras";
  document.getElementById("exp-titulo").textContent = ehInflu
    ? "Exportar Relatorio: Influenciadoras"
    : "Exportar Relatorio: Rastreador IG";
  document.getElementById("exp-wrap-nota").classList.toggle("hidden", !ehInflu);

  const gruposEl = document.getElementById("exp-grupos");
  if (ehInflu) {
    const grupos = [
      ["sugerida", "Sugeridas", true],
      ["aprovada", "Aprovadas", true],
      ["convidada", "Convidadas", true],
      ["visitou", "Visitou / Referencia", false],
      ["descartada", "Reprovadas", false],
    ];
    gruposEl.innerHTML = grupos
      .map(
        ([val, lbl, chk]) =>
          `<label class="check-label"><input type="checkbox" class="exp-grupo-chk" value="${val}" ${chk ? "checked" : ""} onchange="atualizarListaExportacao()" /> ${lbl}</label>`
      )
      .join("");
  } else {
    const grupos = [
      ["ativos", "Ativos", true],
      ["pausados", "Pausados", false],
    ];
    gruposEl.innerHTML = grupos
      .map(
        ([val, lbl, chk]) =>
          `<label class="check-label"><input type="checkbox" class="exp-grupo-chk" value="${val}" ${chk ? "checked" : ""} onchange="atualizarListaExportacao()" /> ${lbl}</label>`
      )
      .join("");
  }

  const cols = ehInflu ? COLUNAS_EXPORT_INFLU : COLUNAS_EXPORT_PERFIS;
  document.getElementById("exp-colunas").innerHTML = cols
    .map(
      (c) =>
        `<label class="check-label"><input type="checkbox" class="exp-col-chk" value="${c.id}" ${c.padrao ? "checked" : ""} /> ${c.rotulo}</label>`
    )
    .join("");

  atualizarListaExportacao();
  document.getElementById("modal-exportar").classList.remove("hidden");
}

function fecharModalExportacao() {
  document.getElementById("modal-exportar").classList.add("hidden");
}

function _obterCandidatosExportacao() {
  const gruposAtivos = new Set(
    Array.from(document.querySelectorAll(".exp-grupo-chk:checked")).map((el) => el.value)
  );
  const busca = (document.getElementById("exp-busca-perfil")?.value || "").trim().toLowerCase();

  if (exportTipoAtual === "influenciadoras") {
    const notaMin = Number(document.getElementById("exp-nota-min")?.value || 0);
    return cacheInflus
      .filter((i) => {
        if (!gruposAtivos.has(i.status)) return false;
        if (notaMin > 0 && (i.nota_ia == null || Number(i.nota_ia) < notaMin)) return false;
        if (busca && !`${i.username || ""} ${i.nome || ""}`.toLowerCase().includes(busca)) return false;
        return true;
      })
      .sort((a, b) => (b.nota_ia ?? -1) - (a.nota_ia ?? -1));
  }

  return cachePerfis.filter((p) => {
    const st = p.monitorar ? "ativos" : "pausados";
    if (!gruposAtivos.has(st)) return false;
    if (busca && !`${p.username || ""} ${p.nome_marca || ""}`.toLowerCase().includes(busca)) return false;
    return true;
  });
}

function atualizarListaExportacao() {
  const itens = _obterCandidatosExportacao();
  const selecionados = itens.filter((x) => !exportDesmarcados.has(x.username));
  document.getElementById("exp-contagem").textContent = String(selecionados.length);

  const box = document.getElementById("exp-lista-perfis");
  box.textContent = "";
  if (!itens.length) {
    const vazio = document.createElement("span");
    vazio.className = "muted";
    vazio.textContent = "Nenhum perfil corresponde aos filtros escolhidos.";
    box.appendChild(vazio);
    return;
  }

  for (const x of itens.slice(0, 200)) {
    const uname = String(x.username || "");
    const label = document.createElement("label");
    label.className = "check-label";

    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.checked = !exportDesmarcados.has(uname);
    chk.addEventListener("change", () => togglePerfilExport(uname, chk.checked));

    const extra =
      exportTipoAtual === "influenciadoras" && x.nota_ia != null ? ` (${Number(x.nota_ia)})` : "";
    label.appendChild(chk);
    label.appendChild(document.createTextNode(` @${uname}${extra}`));
    box.appendChild(label);
  }
}

function togglePerfilExport(username, checked) {
  if (checked) {
    exportDesmarcados.delete(username);
  } else {
    exportDesmarcados.add(username);
  }
  const itens = _obterCandidatosExportacao();
  const selecionados = itens.filter((x) => !exportDesmarcados.has(x.username));
  document.getElementById("exp-contagem").textContent = String(selecionados.length);
}

function alternarTodosPerfisExport(marcarTodos) {
  const itens = _obterCandidatosExportacao();
  if (marcarTodos) {
    itens.forEach((x) => exportDesmarcados.delete(x.username));
  } else {
    itens.forEach((x) => exportDesmarcados.add(x.username));
  }
  atualizarListaExportacao();
}

function confirmarExportacao() {
  const formato = document.getElementById("exp-formato").value;
  const colsBase = exportTipoAtual === "influenciadoras" ? COLUNAS_EXPORT_INFLU : COLUNAS_EXPORT_PERFIS;
  const colsAtivasIds = new Set(
    Array.from(document.querySelectorAll(".exp-col-chk:checked")).map((el) => el.value)
  );
  const cols = colsBase.filter((c) => colsAtivasIds.has(c.id));
  if (!cols.length) {
    alert("Selecione pelo menos uma coluna de dados.");
    return;
  }

  const itens = _obterCandidatosExportacao().filter((x) => !exportDesmarcados.has(x.username));
  if (!itens.length) {
    alert("Selecione pelo menos um perfil para exportar.");
    return;
  }

  const dataStr = new Date().toISOString().slice(0, 10);
  if (formato === "csv") {
    const linhas = [cols.map((c) => _csvCelula(c.rotulo)).join(";")];
    for (const item of itens) {
      linhas.push(cols.map((c) => _csvCelula(c.fn(item))).join(";"));
    }
    _baixarArquivo(
      `sonar-ig-${exportTipoAtual}-${dataStr}.csv`,
      "\uFEFF" + linhas.join("\r\n"),
      "text/csv;charset=utf-8;"
    );
  } else {
    const titulo = exportTipoAtual === "influenciadoras" ? "Influenciadoras" : "Rastreador IG";
    const linhas = [
      `# Relatorio Personalizado Sonar IG: ${titulo}`,
      `Gerado em: ${new Date().toLocaleString("pt-BR")} | Perfis: ${itens.length}`,
      "",
      ...itens.map((item) => "- " + cols.map((c) => `${c.rotulo}: ${c.fn(item)}`).join(" | ")),
    ];
    _baixarArquivo(
      `sonar-ig-${exportTipoAtual}-${dataStr}.md`,
      linhas.join("\n"),
      "text/markdown;charset=utf-8;"
    );
  }
  fecharModalExportacao();
}

document.getElementById("exp-nota-min").addEventListener("input", atualizarListaExportacao);
document.getElementById("exp-busca-perfil").addEventListener("input", atualizarListaExportacao);

const SAUDACOES_CONVITE = [
  "Oi, {nome}! Tudo bão? ☕🤎",
  "Olá, {nome}! Tudo bão por aí? ☕🤎",
  "Oii {nome}! Tudo bem? ☕🤎",
  "Oi {nome}, tudo certinho? ☕🤎",
  "Olá {nome}! Tudo joia? ☕🤎",
];

const APRESENTACOES_CONVITE = [
  "Somos da equipe {marca}! Gostamos muito do seu perfil e adoraríamos propor uma parceria com você!",
  "Aqui é da equipe {marca}! Acompanhamos seu perfil por aqui e adoraríamos propor uma parceria com você!",
  "Somos do time {marca}! Curtimos demais o seu conteúdo e gostaríamos muito de propor uma parceria com você!",
  "Somos da equipe {marca}! Seu perfil chamou muito a nossa atenção e adoraríamos propor uma parceria com você!",
];

const CONVITES_MEIO = [
  "Queremos te convidar para visitar uma de nossas unidades e produzir um vídeo mostrando sua experiência, o ambiente e os sabores que experimentar, além de apresentar {oferta}",
  "Adoraríamos te receber em uma de nossas unidades para gravar um vídeo mostrando a sua visita, o clima da loja e o que experimentar por lá, além de apresentar {oferta}",
  "Queremos te convidar para conhecer uma de nossas lojas e produzir um conteúdo mostrando sua experiência, o ambiente e nossos sabores, além de contar sobre {oferta}",
];

const BENEFICIOS_CONVITE = [
  "Oferecemos um voucher de {voucher} para consumir durante a visita, em troca da produção e publicação do vídeo em collab com nosso perfil.",
  "Disponibilizamos um voucher de {voucher} para você aproveitar na visita, em troca da produção e publicação do vídeo em collab com o nosso perfil.",
  "Para a visita, oferecemos um voucher de {voucher} para consumo na loja, em troca da criação e publicação do vídeo em collab com nosso perfil.",
];

const FECHAMENTOS_CONVITE = [
  "Se tiver interesse, entre em contato com a gente pelo WhatsApp: {whatsapp}",
  "Se curtiu a ideia, chama a gente no WhatsApp para combinarmos certinho: {whatsapp}",
  "Caso tenha interesse, fala com a nossa equipe pelo WhatsApp: {whatsapp}",
  "Se fizer sentido para você, manda uma mensagem pra gente no WhatsApp: {whatsapp}",
];

let indiceFilaConvite = 0;
let ultimoPerfilConviteId = null;
const puladosConvite = new Set();

function _primeiroNome(item) {
  const bruto = String(item.nome || "").trim();
  if (bruto) {
    const primeiro = bruto.split(/\s+/)[0].replace(/[^A-Za-zÀ-ÿ]/g, "");
    if (primeiro.length >= 2) {
      return primeiro.charAt(0).toUpperCase() + primeiro.slice(1).toLowerCase();
    }
  }
  return `@${escUser(item.username)}`;
}

function _sortear(lista) {
  return lista[Math.floor(Math.random() * lista.length)];
}

const CHAVE_MODELOS_STORAGE = "sonar_ig_modelos_convite_v1";

function carregarModelosSalvos() {
  try {
    const raw = localStorage.getItem(CHAVE_MODELOS_STORAGE);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function salvarModelosStorage(lista) {
  try {
    localStorage.setItem(CHAVE_MODELOS_STORAGE, JSON.stringify(lista));
  } catch {}
}

function aplicarPlaceholdersModelo(texto, item) {
  const nome = _primeiroNome(item);
  const marca = (document.getElementById("convite-marca-nome")?.value || "Cheirin Bão").trim();
  const oferta = (
    document.getElementById("convite-oferta")?.value ||
    "nossa campanha de Natal, que vai dar um BYD 0KM de presente! 🎄🚗"
  ).trim();
  const voucher = (document.getElementById("convite-voucher")?.value || "R$ 150").trim();
  const whatsapp = (document.getElementById("convite-whatsapp")?.value || "(35) 99885-5589").trim();
  return String(texto || "")
    .replace(/\{nome\}/gi, nome)
    .replace(/\{marca\}/gi, marca)
    .replace(/\{oferta\}/gi, oferta)
    .replace(/\{voucher\}/gi, voucher)
    .replace(/\{whatsapp\}/gi, whatsapp);
}

function renderizarModelosSalvos() {
  const box = document.getElementById("lista-modelos-salvos");
  if (!box) return;
  const modelos = carregarModelosSalvos();
  if (!modelos.length) {
    box.innerHTML = '<p class="muted">Nenhum modelo salvo ainda. Enquanto estiver vazio, o sistema usa as variacoes automaticas padrao.</p>';
    return;
  }
  box.innerHTML = modelos
    .map(
      (m, idx) => `
      <div class="card" style="padding:12px; background: var(--surface-2);">
        <div class="topbar">
          <strong>${esc(m.titulo)}</strong>
          <div class="actions">
            <button type="button" class="btn btn-secondary btn-sm" onclick="usarModeloSalvo(${Number(idx)})">Usar agora</button>
            <button type="button" class="btn btn-danger btn-sm" onclick="excluirModeloSalvo(${Number(idx)})">Excluir</button>
          </div>
        </div>
        <p class="muted" style="white-space: pre-wrap;">${esc(m.texto)}</p>
      </div>`
    )
    .join("");
}

function usarModeloSalvo(idx) {
  const modelos = carregarModelosSalvos();
  const m = modelos[idx];
  const fila = _obterFilaAprovadas();
  if (!m) return;
  const atual = fila[indiceFilaConvite] || { username: "perfil", nome: "" };
  document.getElementById("convite-texto").value = aplicarPlaceholdersModelo(m.texto, atual);
}

function excluirModeloSalvo(idx) {
  const modelos = carregarModelosSalvos();
  modelos.splice(idx, 1);
  salvarModelosStorage(modelos);
  renderizarModelosSalvos();
}

window.usarModeloSalvo = usarModeloSalvo;
window.excluirModeloSalvo = excluirModeloSalvo;

document.getElementById("form-salvar-modelo").addEventListener("submit", (e) => {
  e.preventDefault();
  const titulo = document.getElementById("modelo-titulo").value.trim();
  const texto = document.getElementById("modelo-corpo").value.trim();
  if (!titulo || !texto) return;
  const modelos = carregarModelosSalvos();
  modelos.unshift({ titulo, texto });
  salvarModelosStorage(modelos);
  document.getElementById("modelo-titulo").value = "";
  document.getElementById("modelo-corpo").value = "";
  renderizarModelosSalvos();
  atualizarCardConvite(true);
});

let mensagemOficialNuvem = "";

async function carregarConfigConviteNuvem() {
  if (!orgAtual) return;
  try {
    const data = await apiFetch(`/api/config/convite/${orgAtual.id}`);
    const cfg = data.config || {};
    if (cfg.mensagem_oficial) {
      mensagemOficialNuvem = cfg.mensagem_oficial;
    }
    if (cfg.marca && document.getElementById("convite-marca-nome")) {
      document.getElementById("convite-marca-nome").value = cfg.marca;
    }
    if (cfg.oferta && document.getElementById("convite-oferta")) {
      document.getElementById("convite-oferta").value = cfg.oferta;
    }
    if (cfg.voucher && document.getElementById("convite-voucher")) {
      document.getElementById("convite-voucher").value = cfg.voucher;
    }
    if (cfg.whatsapp && document.getElementById("convite-whatsapp")) {
      document.getElementById("convite-whatsapp").value = cfg.whatsapp;
    }
  } catch {}
}

async function salvarMensagemOficialNuvem() {
  if (!orgAtual) return;
  const targetOrg = obterOrgEscrita();
  if (!targetOrg) {
    alert("Selecione uma agencia especifica para salvar a mensagem oficial.");
    return;
  }
  const texto = formatarParagrafosConvite(document.getElementById("convite-texto").value);
  if (!texto) {
    alert("Escreva a mensagem antes de salvar na nuvem.");
    return;
  }
  const fb = document.getElementById("convite-feedback");
  fb.textContent = "Salvando mensagem oficial na nuvem...";
  try {
    await apiFetch(`/api/config/convite/${targetOrg}`, {
      method: "PUT",
      body: JSON.stringify({
        mensagem_oficial: texto,
        marca: document.getElementById("convite-marca-nome")?.value || "Cheirin Bão",
        oferta: document.getElementById("convite-oferta")?.value || "",
        voucher: document.getElementById("convite-voucher")?.value || "R$ 150",
        whatsapp: document.getElementById("convite-whatsapp")?.value || "(35) 99885-5589",
      }),
    });
    mensagemOficialNuvem = texto;
    fb.textContent = "Mensagem oficial salva na nuvem! A extensao de todos ja vai usar este texto automaticamente.";
  } catch (err) {
    fb.textContent = `Erro ao salvar na nuvem: ${err.message}`;
  }
}

window.salvarMensagemOficialNuvem = salvarMensagemOficialNuvem;

function gerarMensagemVariada(item) {
  const modelos = carregarModelosSalvos();
  if (modelos.length) {
    const escolhido = _sortear(modelos);
    return formatarParagrafosConvite(aplicarPlaceholdersModelo(escolhido.texto, item));
  }
  const base = mensagemOficialNuvem || MENSAGEM_ORIGINAL_CONVITE;
  return formatarParagrafosConvite(aplicarPlaceholdersModelo(base, item));
}

function _obterFilaAprovadas() {
  return cacheInflus
    .filter((i) => i.status === "aprovada" && !puladosConvite.has(i.id))
    .sort((a, b) => (b.nota_ia ?? -1) - (a.nota_ia ?? -1));
}

function _contarConvidadasHoje() {
  const hoje = new Date().toISOString().slice(0, 10);
  return cacheInflus.filter(
    (i) => i.status === "convidada" && String(i.atualizado_em || "").slice(0, 10) === hoje
  ).length;
}

function atualizarCardConvite(forcarNovaVariacao) {
  const elTitulo = document.getElementById("convite-perfil-titulo");
  if (!elTitulo) return;
  renderizarModelosSalvos();

  const meta = 50;
  const hoje = _contarConvidadasHoje();
  const fila = _obterFilaAprovadas();
  const pct = Math.min(100, Math.round((hoje / meta) * 100));

  document.getElementById("kpi-convites-hoje").textContent = `${hoje} / ${meta}`;
  document.getElementById("kpi-fila-aprovadas").textContent = String(fila.length);
  document.getElementById("kpi-meta-restante").textContent = String(Math.max(0, meta - hoje));
  document.getElementById("convite-meta-pct").textContent = `${pct}%`;
  document.getElementById("convite-meta-bar").style.width = `${pct}%`;

  const btnEnviar = document.getElementById("btn-enviar-convite-assistido");
  const txtArea = document.getElementById("convite-texto");

  if (!fila.length) {
    ultimoPerfilConviteId = null;
    elTitulo.textContent = "Nenhuma influenciadora aprovada aguardando envio";
    document.getElementById("convite-perfil-meta").textContent =
      "Va na aba Influenciadoras e clique em Aprovar nos perfis que deseja colocar nesta fila de 50/dia.";
    txtArea.value = "";
    btnEnviar.disabled = true;
    return;
  }

  btnEnviar.disabled = false;
  if (indiceFilaConvite >= fila.length) indiceFilaConvite = 0;
  const atual = fila[indiceFilaConvite];

  elTitulo.textContent = `@${atual.username}${atual.nome ? ` (${atual.nome})` : ""}`;
  document.getElementById("convite-perfil-meta").textContent =
    `Nota IA: ${atual.nota_ia ?? "-"} | Seguidores: ${atual.seguidores ? Number(atual.seguidores).toLocaleString("pt-BR") : "-"}${atual.justificativa_ia ? ` | ${String(atual.justificativa_ia).slice(0, 120)}` : ""}`;
  const linkPerfil = document.getElementById("link-ver-perfil-convite");
  if (linkPerfil) {
    linkPerfil.href = `https://instagram.com/${atual.username}`;
  }

  if (forcarNovaVariacao || ultimoPerfilConviteId !== atual.id) {
    ultimoPerfilConviteId = atual.id;
    txtArea.value = gerarMensagemVariada(atual);
  }
}

function pularConviteAtual() {
  const fila = _obterFilaAprovadas();
  if (!fila.length) return;
  puladosConvite.add(fila[indiceFilaConvite].id);
  atualizarCardConvite(true);
}

async function enviarConviteAssistido() {
  const fila = _obterFilaAprovadas();
  if (!fila.length || !orgAtual) return;
  const atual = fila[indiceFilaConvite];
  const texto = formatarParagrafosConvite(document.getElementById("convite-texto").value);
  const fb = document.getElementById("convite-feedback");

  if (texto) {
    document.getElementById("convite-texto").value = texto;
    try {
      await navigator.clipboard.writeText(textoParaClipboardInstagram(texto));
    } catch {}
  }

  window.open(`https://ig.me/m/${atual.username}`, "_blank", "noopener");
  fb.textContent = `Mensagem copiada e chat DM aberto para @${atual.username}! Na aba que abriu, aperte Ctrl+V e Enter.`;

  await decidirInfluenciadora(atual.id, "convidada");
  ultimoPerfilConviteId = null;
  atualizarCardConvite(true);
}

window.atualizarCardConvite = atualizarCardConvite;
window.pularConviteAtual = pularConviteAtual;
window.enviarConviteAssistido = enviarConviteAssistido;

window.alternarPerfil = alternarPerfil;
window.decidirInfluenciadora = decidirInfluenciadora;
window.copiarEMarcarConvidada = copiarEMarcarConvidada;
window.abrirModalExportacao = abrirModalExportacao;
window.fecharModalExportacao = fecharModalExportacao;
window.atualizarListaExportacao = atualizarListaExportacao;
window.togglePerfilExport = togglePerfilExport;
window.alternarTodosPerfisExport = alternarTodosPerfisExport;
window.confirmarExportacao = confirmarExportacao;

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
    atualizarCardConvite(false);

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

async function inicializarAppLogado(sessao) {
  sessaoAtual = sessao;
  salvarSessaoLocal(sessao);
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
      carregarAdminUsuarios();
      carregarLogsAcesso();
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
        listaOrgs.map((o) => `<option value="${esc(o.id)}">${esc(o.nome)} (${esc(o.plano)})</option>`).join("");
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

    await carregarConfigConviteNuvem();
    await carregarDadosOrganizacao();
    if (intervaloAtualizacao) clearInterval(intervaloAtualizacao);
    intervaloAtualizacao = setInterval(() => {
      if (sessaoAtual && orgAtual) carregarDadosOrganizacao();
    }, 4000);
  } catch (err) {
    if (!sessaoAtual) return;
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
    await carregarConfigConviteNuvem();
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
document.getElementById("filtro-perfis-tipo").addEventListener("change", renderizarPerfis);
document.getElementById("busca-influs").addEventListener("input", renderizarInfluenciadoras);
document.getElementById("filtro-influs").addEventListener("change", renderizarInfluenciadoras);

document.getElementById("form-editar-perfil").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!orgAtual) return;
  const perfilId = Number(document.getElementById("edit-perfil-id").value);
  const perfil = cachePerfis.find((p) => Number(p.id) === perfilId);
  const targetOrg = obterOrgEscrita(perfil);
  if (!targetOrg) return;
  const username = document.getElementById("edit-perfil-user").value.trim();
  const nomeMarca = document.getElementById("edit-perfil-marca").value.trim();
  const tipo = document.getElementById("edit-perfil-tipo").value;
  const monitorar = document.getElementById("edit-perfil-monitorar").checked;
  try {
    await apiFetch(`/api/perfis/${targetOrg}/${perfilId}`, {
      method: "PATCH",
      body: JSON.stringify({
        username,
        nome_marca: nomeMarca,
        tipo,
        monitorar,
      }),
    });
    fecharModalEditarPerfil();
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao salvar alteracoes: ${err.message}`);
  }
});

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

function voltarParaEtapaSenha() {
  preAuthAtual = null;
  document.getElementById("form-2fa")?.classList.add("hidden");
  document.getElementById("form-auth")?.classList.remove("hidden");
  const fb2 = document.getElementById("twofa-feedback");
  if (fb2) fb2.textContent = "";
  const cod = document.getElementById("twofa-codigo");
  if (cod) cod.value = "";
}

document.getElementById("btn-voltar-login").addEventListener("click", voltarParaEtapaSenha);
document.getElementById("btn-copiar-chave-2fa").addEventListener("click", () => {
  const chave = document.getElementById("twofa-chave-manual").textContent || "";
  if (chave) {
    navigator.clipboard?.writeText(chave).catch(() => {});
    document.getElementById("twofa-feedback").textContent = "Chave manual copiada!";
  }
});

function coletarTelemetriaCliente() {
  try {
    return {
      fuso_horario: Intl.DateTimeFormat().resolvedOptions().timeZone || null,
      tela: window.screen ? `${window.screen.width}x${window.screen.height}` : null,
      viewport: `${window.innerWidth || 0}x${window.innerHeight || 0}`,
      idioma: navigator.language || null,
      idiomas: Array.isArray(navigator.languages) ? navigator.languages.slice(0, 5) : null,
      plataforma: navigator.platform || null,
      nucleos_cpu: typeof navigator.hardwareConcurrency === "number" ? navigator.hardwareConcurrency : null,
      memoria_gb: typeof navigator.deviceMemory === "number" ? navigator.deviceMemory : null,
      touch_points: typeof navigator.maxTouchPoints === "number" ? navigator.maxTouchPoints : null,
    };
  } catch {
    return null;
  }
}

document.getElementById("form-auth").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = document.getElementById("auth-email").value.trim();
  const senha = document.getElementById("auth-senha").value;
  const feedback = document.getElementById("auth-feedback");
  feedback.textContent = "Validando credenciais...";

  try {
    const data = await apiFetch("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, senha, telemetria: coletarTelemetriaCliente() }),
    });
    preAuthAtual = data;
    feedback.textContent = "";
    document.getElementById("form-auth").classList.add("hidden");
    document.getElementById("form-2fa").classList.remove("hidden");
    document.getElementById("twofa-feedback").textContent = "";
    document.getElementById("twofa-codigo").value = "";

    const boxSetup = document.getElementById("box-2fa-setup");
    const boxLogin = document.getElementById("box-2fa-login");
    if (data.requires_2fa_setup) {
      boxSetup.classList.remove("hidden");
      boxLogin.classList.add("hidden");
      document.getElementById("twofa-qr-img").src = data.qr_code_data_uri;
      document.getElementById("twofa-chave-manual").textContent = data.chave_manual;
    } else {
      boxSetup.classList.add("hidden");
      boxLogin.classList.remove("hidden");
      document.getElementById("twofa-email-alvo").textContent = data.email || email;
    }
    document.getElementById("twofa-codigo").focus();
  } catch (err) {
    feedback.textContent = err.message;
  }
});

document.getElementById("form-2fa").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!preAuthAtual?.pre_auth_token) {
    voltarParaEtapaSenha();
    return;
  }
  const codigo = document.getElementById("twofa-codigo").value.trim();
  const fb = document.getElementById("twofa-feedback");
  fb.textContent = "Verificando codigo 2FA...";

  try {
    const sessao = await apiFetch("/api/auth/2fa/verificar", {
      method: "POST",
      body: JSON.stringify({
        pre_auth_token: preAuthAtual.pre_auth_token,
        codigo,
        telemetria: coletarTelemetriaCliente(),
      }),
    });
    preAuthAtual = null;
    fb.textContent = "";
    document.getElementById("auth-senha").value = "";
    await inicializarAppLogado(sessao);
  } catch (err) {
    fb.textContent = err.message;
  }
});

async function carregarAdminUsuarios() {
  if (!ehSuperAdmin) return;
  try {
    const data = await apiFetch("/api/admin/usuarios");
    const usuarios = data.usuarios || [];
    const tbody = document.getElementById("tabela-admin-users");
    if (!tbody) return;
    if (!usuarios.length) {
      tbody.innerHTML = '<tr><td colspan="3" class="muted">Nenhum usuario cadastrado.</td></tr>';
      return;
    }
    tbody.innerHTML = usuarios
      .map(
        (u) => `
        <tr>
          <td>${esc(u.email || "-")}</td>
          <td><span class="badge ${u.totp_enabled ? "concluida" : "pendente"}">${u.totp_enabled ? "2FA Ativo" : "Pendente (1o login)"}</span></td>
          <td>
            ${
              u.totp_enabled
                ? `<button type="button" class="btn btn-secondary btn-sm" onclick="resetar2FAUsuario('${esc(u.id)}', '${esc(u.email || "")}')">Resetar 2FA</button>`
                : '<span class="muted">Configura ao entrar</span>'
            }
          </td>
        </tr>`
      )
      .join("");
  } catch (err) {
    const tbody = document.getElementById("tabela-admin-users");
    if (tbody) tbody.innerHTML = `<tr><td colspan="3" class="muted">Erro: ${esc(err.message)}</td></tr>`;
  }
}

async function resetar2FAUsuario(userId, email) {
  if (!confirm(`Resetar o autenticador 2FA de ${email}? No proximo login, o usuario precisara escanear um novo QR Code.`)) {
    return;
  }
  try {
    await apiFetch(`/api/admin/usuarios/${userId}/resetar-2fa`, { method: "POST" });
    await carregarAdminUsuarios();
    alert(`2FA de ${email} resetado com sucesso.`);
  } catch (err) {
    alert(`Erro ao resetar 2FA: ${err.message}`);
  }
}

window.resetar2FAUsuario = resetar2FAUsuario;

let cacheLogsAcesso = [];

async function carregarLogsAcesso() {
  if (!ehSuperAdmin) return;
  const tbody = document.getElementById("tabela-logs-acesso");
  if (!tbody) return;
  const apenasFalhas = document.getElementById("filtro-logs-acesso")?.value === "falhas";
  const busca = (document.getElementById("busca-logs-acesso")?.value || "").trim();
  try {
    const qs = new URLSearchParams({
      limite: "150",
      apenas_falhas: apenasFalhas ? "true" : "false",
    });
    if (busca) qs.set("busca", busca);
    const data = await apiFetch(`/api/admin/logs-acesso?${qs.toString()}`);
    cacheLogsAcesso = data.logs || [];
    const res = data.resumo || {};

    const elTot = document.getElementById("kpi-logs-total");
    const elFal = document.getElementById("kpi-logs-falhas");
    const elIps = document.getElementById("kpi-logs-ips");
    const elBot = document.getElementById("kpi-logs-bots");
    if (elTot) elTot.textContent = String(res.exibidos ?? cacheLogsAcesso.length);
    if (elFal) elFal.textContent = String(res.falhas ?? 0);
    if (elIps) elIps.textContent = String(res.ips_unicos ?? 0);
    if (elBot) elBot.textContent = String(res.automacoes_ou_bots ?? 0);

    if (!cacheLogsAcesso.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">Nenhum registro de acesso encontrado para este filtro.</td></tr>';
      return;
    }

    tbody.innerHTML = cacheLogsAcesso
      .map((l, idx) => {
        const dt = l.criado_em ? new Date(l.criado_em).toLocaleString("pt-BR") : "-";
        const det = l.detalhes || {};
        const tel = det.telemetria_navegador || {};
        const localTxt = [l.pais || det.pais, det.cidade, det.datacenter_edge]
          .filter(Boolean)
          .join(" · ");
        const dispTxt = [
          det.sistema_operacional,
          det.navegador,
          tel.tela,
          tel.fuso_horario || det.fuso_rede,
        ]
          .filter(Boolean)
          .join(" · ");
        const badgeCls = l.sucesso ? "concluida" : "erro";
        const alertaXff = det.spoofing_xff_detectado
          ? `<div class="muted" style="color: var(--warning);">XFF falso: ${esc(det.x_forwarded_for || "")}</div>`
          : "";
        const alertaBot = det.eh_automacao_ou_ferramenta
          ? `<span class="badge erro" style="margin-right:4px;">BOT/SCRIPT</span>`
          : "";
        return `
        <tr>
          <td class="muted">${esc(dt)}</td>
          <td>
            <span class="badge ${badgeCls}">${esc(l.evento)} (${Number(l.status_http) || 0})</span>
            ${l.motivo ? `<div class="muted" style="max-width:220px;">${esc(l.motivo)}</div>` : ""}
          </td>
          <td>
            <strong>${esc(l.ip || "-")}</strong>
            ${localTxt ? `<div class="muted">${esc(localTxt)}</div>` : ""}
            ${alertaXff}
          </td>
          <td>
            ${l.email_tentado ? `<div><strong>${esc(l.email_tentado)}</strong></div>` : ""}
            <div class="muted">${esc(l.metodo || "")} ${esc(l.rota || "")}</div>
          </td>
          <td>
            <div>${alertaBot}${esc(dispTxt || l.user_agent || "-")}</div>
            ${l.origem ? `<div class="muted">${esc(l.origem)}</div>` : ""}
          </td>
          <td>
            <button type="button" class="btn btn-secondary btn-sm" onclick="verDetalheLog(${Number(idx)})">Ver tudo</button>
          </td>
        </tr>`;
      })
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">Erro ao carregar auditoria: ${esc(err.message)}</td></tr>`;
  }
}

function verDetalheLog(idx) {
  const item = cacheLogsAcesso[idx];
  if (!item) return;
  const pre = document.getElementById("detalhe-log-json");
  if (pre) pre.textContent = JSON.stringify(item, null, 2);
  document.getElementById("modal-detalhe-log")?.classList.remove("hidden");
}

function fecharModalDetalheLog() {
  document.getElementById("modal-detalhe-log")?.classList.add("hidden");
}

function exportarLogsAcessoCSV() {
  if (!cacheLogsAcesso.length) {
    alert("Nenhum log carregado para exportar.");
    return;
  }
  const cab = ["Data_Hora", "Evento", "Sucesso", "HTTP", "IP", "Pais", "Email_Tentado", "Metodo", "Rota", "Motivo", "User_Agent", "Detalhes_JSON"];
  const linhas = [cab.map(_csvCelula).join(";")];
  for (const l of cacheLogsAcesso) {
    linhas.push(
      [
        l.criado_em || "",
        l.evento || "",
        l.sucesso ? "SIM" : "NAO",
        l.status_http ?? "",
        l.ip || "",
        l.pais || "",
        l.email_tentado || "",
        l.metodo || "",
        l.rota || "",
        l.motivo || "",
        l.user_agent || "",
        JSON.stringify(l.detalhes || {}),
      ]
        .map(_csvCelula)
        .join(";")
    );
  }
  const dataStr = new Date().toISOString().slice(0, 10);
  _baixarArquivo(`sonar-ig-auditoria-ips-${dataStr}.csv`, "\uFEFF" + linhas.join("\r\n"), "text/csv;charset=utf-8;");
}

document.getElementById("filtro-logs-acesso")?.addEventListener("change", carregarLogsAcesso);
document.getElementById("busca-logs-acesso")?.addEventListener("change", carregarLogsAcesso);

window.carregarLogsAcesso = carregarLogsAcesso;
window.verDetalheLog = verDetalheLog;
window.fecharModalDetalheLog = fecharModalDetalheLog;
window.exportarLogsAcessoCSV = exportarLogsAcessoCSV;

async function carregarAdminOrgs() {
  if (!ehSuperAdmin) return;
  try {
    const data = await apiFetch("/api/admin/organizacoes");
    const orgs = data.organizacoes || [];
    const sel = document.getElementById("admin-user-org");
    sel.innerHTML = orgs
      .map((o) => `<option value="${esc(o.id)}">${esc(o.nome)} (${esc(o.plano)})</option>`)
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
          <td>${esc(o.nome)}</td>
          <td>${esc(o.plano)}</td>
          <td>${esc((o.modulos_ativos || []).join(", "))}</td>
          <td><span class="badge ${o.ativo ? "concluida" : "erro"}">${o.ativo ? "Ativa" : "Bloqueada"}</span></td>
          <td>
            <button class="btn btn-secondary btn-sm" onclick="alternarStatusOrg('${esc(o.id)}', ${!o.ativo})">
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
    await carregarAdminUsuarios();
  } catch (err) {
    fb.textContent = `Erro: ${err.message}`;
  }
});

document.getElementById("btn-sair").addEventListener("click", async () => {
  try {
    if (sessaoAtual?.access_token) {
      await apiFetch("/api/auth/logout", { method: "POST" });
    }
  } catch {}
  encerrarSessaoUI("");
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
    await carregarConfigConviteNuvem();
    await carregarDadosOrganizacao();
  } catch (err) {
    alert(`Erro ao salvar perfil: ${err.message}`);
  }
});

function verificarAvisoExtensao() {
  const card = document.getElementById("card-aviso-extensao");
  if (!card) return;
  const ehMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
  const instalada = Boolean(document.documentElement.dataset.sonarExtensao);
  const dispensou = localStorage.getItem("sonar_extensao_dispensada") === "1";
  card.classList.toggle("hidden", ehMobile || instalada || dispensou);
}

function dispensarAvisoExtensao() {
  localStorage.setItem("sonar_extensao_dispensada", "1");
  document.getElementById("card-aviso-extensao")?.classList.add("hidden");
}

function abrirModalExtensao() {
  document.getElementById("modal-extensao")?.classList.remove("hidden");
}

function fecharModalExtensao() {
  document.getElementById("modal-extensao")?.classList.add("hidden");
}

function copiarTextoSimples(txt) {
  navigator.clipboard.writeText(txt);
  alert(`Copiado: ${txt} (abra uma nova aba e aperte Ctrl+V e Enter)`);
}

window.dispensarAvisoExtensao = dispensarAvisoExtensao;
window.abrirModalExtensao = abrirModalExtensao;
window.fecharModalExtensao = fecharModalExtensao;
window.copiarTextoSimples = copiarTextoSimples;

setTimeout(verificarAvisoExtensao, 1500);

(async () => {
  const sessaoSalva = carregarSessaoLocal();
  if (sessaoSalva?.access_token && sessaoSalva?.user?.email) {
    await inicializarAppLogado(sessaoSalva);
  }
})();
