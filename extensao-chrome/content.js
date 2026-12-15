const API_URL = "https://sonar-ig-backend.onrender.com";

if (window.location.hostname === "sonar-ig.vercel.app") {
  document.documentElement.dataset.sonarExtensao = "1.0.2";
  const _lerBridge = () => {
    try {
      const raw = localStorage.getItem("sonar_ext_bridge");
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && parsed.access_token) {
          chrome.storage.local.set({ sonar_sessao: parsed });
        }
      }
    } catch {}
  };
  _lerBridge();
  setInterval(_lerBridge, 2000);
  window.addEventListener("message", (event) => {
    if (event.origin !== "https://sonar-ig.vercel.app") return;
    if (event.data && event.data.tipo === "SONAR_IG_SYNC_SESSAO" && event.data.sessao) {
      chrome.storage.local.set({ sonar_sessao: event.data.sessao });
    }
  });
}

const ROTAS_IGNORADAS = new Set([
  "", "explore", "reels", "direct", "accounts", "stories", "p", "reel", "tv", "emails", "legal",
]);

let ultimoUserLido = "";
let dadoAtual = null;
let proximaSugerida = null;
let mensagemOficialNuvem = "";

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
  return s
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
    })
    .join("\n\n");
}

function extrairUsernameDaUrl() {
  const partes = window.location.pathname.split("/").filter(Boolean);
  if (!partes.length) return "";
  const primeiro = partes[0].toLowerCase();
  if (ROTAS_IGNORADAS.has(primeiro)) return "";
  if (!/^[a-z0-9._]{2,40}$/.test(primeiro)) return "";
  return primeiro;
}

function garantirBarra() {
  let barra = document.getElementById("sonar-ig-barra");
  if (!barra) {
    barra = document.createElement("div");
    barra.id = "sonar-ig-barra";
    barra.innerHTML = `
      <div class="sonar-top" id="sonar-drag-handle" title="Arraste para mover de lugar">
        <span class="sonar-title" id="sonar-user">Sonar IG</span>
        <div style="display:flex;align-items:center;gap:6px;">
          <span class="sonar-badge" id="sonar-status">...</span>
          <button class="s-min" id="sonar-btn-min" type="button" title="Minimizar / Expandir">-</button>
        </div>
      </div>
      <div class="sonar-body">
        <div class="sonar-sub" id="sonar-meta">Carregando dados...</div>
        <div class="sonar-actions">
          <button class="s-ok" id="sonar-btn-aprovar">Aprovar</button>
          <button class="s-dm" id="sonar-btn-convite">Convite + DM</button>
          <button class="s-no" id="sonar-btn-reprovar">Reprovar</button>
          <button class="s-sec" id="sonar-btn-proxima">Proxima</button>
        </div>
        <label class="sonar-sub" style="display:flex;align-items:center;gap:6px;cursor:pointer;">
          <input type="checkbox" id="sonar-auto-pular" checked />
          Pular automaticamente para a proxima apos decidir
        </label>
      </div>
    `;
    document.body.appendChild(barra);

    // Restaura posicao e estado minimizado salvos
    try {
      const pos = JSON.parse(localStorage.getItem("sonar_ig_barra_pos") || "null");
      if (pos && typeof pos.left === "number" && typeof pos.top === "number") {
        barra.style.left = `${Math.max(8, Math.min(window.innerWidth - 120, pos.left))}px`;
        barra.style.top = `${Math.max(8, Math.min(window.innerHeight - 60, pos.top))}px`;
        barra.style.right = "auto";
        barra.style.bottom = "auto";
      }
      if (localStorage.getItem("sonar_ig_barra_min") === "1") {
        barra.classList.add("minimizada");
        document.getElementById("sonar-btn-min").textContent = "+";
      }
    } catch {}

    // Botao minimizar / expandir
    document.getElementById("sonar-btn-min").onclick = (e) => {
      e.stopPropagation();
      const min = barra.classList.toggle("minimizada");
      document.getElementById("sonar-btn-min").textContent = min ? "+" : "-";
      try {
        localStorage.setItem("sonar_ig_barra_min", min ? "1" : "0");
      } catch {}
    };

    // Arrastar e mover a barra para qualquer canto da tela
    const handle = document.getElementById("sonar-drag-handle");
    let arrastando = false;
    let offX = 0;
    let offY = 0;

    handle.addEventListener("mousedown", (e) => {
      if (e.target && e.target.tagName === "BUTTON") return;
      arrastando = true;
      const rect = barra.getBoundingClientRect();
      offX = e.clientX - rect.left;
      offY = e.clientY - rect.top;
      barra.style.right = "auto";
      barra.style.bottom = "auto";
      barra.style.left = `${rect.left}px`;
      barra.style.top = `${rect.top}px`;
      e.preventDefault();
    });

    window.addEventListener("mousemove", (e) => {
      if (!arrastando) return;
      const left = Math.max(8, Math.min(window.innerWidth - barra.offsetWidth - 8, e.clientX - offX));
      const top = Math.max(8, Math.min(window.innerHeight - barra.offsetHeight - 8, e.clientY - offY));
      barra.style.left = `${left}px`;
      barra.style.top = `${top}px`;
    });

    window.addEventListener("mouseup", () => {
      if (!arrastando) return;
      arrastando = false;
      try {
        const rect = barra.getBoundingClientRect();
        localStorage.setItem("sonar_ig_barra_pos", JSON.stringify({ left: rect.left, top: rect.top }));
      } catch {}
    });

    document.getElementById("sonar-btn-aprovar").onclick = () => enviarDecisao("aprovada");
    document.getElementById("sonar-btn-reprovar").onclick = () => {
      const motivo = window.prompt("Motivo da reprovacao (opcional):") || null;
      enviarDecisao("descartada", motivo);
    };
    document.getElementById("sonar-btn-convite").onclick = async () => {
      const textoPadrao = [
        "Oi! Tudo bão? ☕🤎",
        "Somos da equipe Cheirin Bão! Gostamos muito do seu perfil e adoraríamos propor uma parceria com você!",
        "Queremos te convidar para visitar uma de nossas unidades e produzir um vídeo mostrando sua experiência, o ambiente e os sabores que experimentar, além de apresentar nossa campanha de Natal, que vai dar um BYD 0KM de presente! 🎄🚗",
        "Oferecemos um voucher de R$ 150 para consumir durante a visita, em troca da produção e publicação do vídeo em collab com nosso perfil.",
        "Se tiver interesse, entre em contato com a gente pelo WhatsApp: (35) 99885-5589.",
      ].join("\n\n");
      const bruto = mensagemOficialNuvem || textoPadrao;
      // Usa caractere invisivel na linha em branco para o chat do Instagram Web nao juntar os paragrafos
      const convite = formatarParagrafosConvite(bruto).replace(/\n\n/g, "\n\u200B\n");
      try {
        await navigator.clipboard.writeText(convite);
      } catch {}
      const alvoDm = ultimoUserLido;
      window.open(`https://ig.me/m/${alvoDm}`, "_blank", "noopener");
      await enviarDecisao("convidada");
    };
    document.getElementById("sonar-btn-proxima").onclick = () => {
      if (proximaSugerida && proximaSugerida.username) {
        window.location.href = `https://www.instagram.com/${proximaSugerida.username}/`;
      } else {
        document.getElementById("sonar-meta").textContent = "Nenhuma proxima sugerida na fila agora.";
      }
    };
  }
  return barra;
}

function obterSessao() {
  return new Promise((resolve) => {
    chrome.storage.local.get(["sonar_sessao"], (res) => resolve(res.sonar_sessao || null));
  });
}

async function carregarPerfilAtual() {
  if (!window.location.hostname.endsWith("instagram.com")) return;
  const user = extrairUsernameDaUrl();
  const barraExistente = document.getElementById("sonar-ig-barra");
  if (!user) {
    if (barraExistente) barraExistente.style.display = "none";
    ultimoUserLido = "";
    return;
  }

  const barra = garantirBarra();
  barra.style.display = "flex";
  if (user === ultimoUserLido) return;
  ultimoUserLido = user;

  document.getElementById("sonar-user").textContent = `@${user} · v1.3`;
  document.getElementById("sonar-status").textContent = "Carregando...";
  document.getElementById("sonar-meta").textContent = "Consultando Sonar IG...";

  const sessao = await obterSessao();
  if (!sessao || !sessao.access_token) {
    document.getElementById("sonar-status").textContent = "Sem login";
    document.getElementById("sonar-meta").textContent =
      "Clique no icone da extensao Sonar IG na barra do navegador para entrar.";
    return;
  }

  try {
    const resp = await fetch(
      `${API_URL}/api/influenciadoras/${sessao.org_id || "todas"}/por-username/${encodeURIComponent(user)}`,
      { headers: { Authorization: `Bearer ${sessao.access_token}` } }
    );
    const data = await resp.json();
    dadoAtual = data.influenciadora || null;
    proximaSugerida = data.proxima || null;
    if (data.mensagem_oficial) {
      mensagemOficialNuvem = data.mensagem_oficial;
    }

    if (dadoAtual) {
      document.getElementById("sonar-status").textContent =
        `${dadoAtual.status}${dadoAtual.nota_ia != null ? ` | Nota ${dadoAtual.nota_ia}` : ""}`;
      document.getElementById("sonar-meta").textContent =
        dadoAtual.justificativa_ia
          ? String(dadoAtual.justificativa_ia).slice(0, 140)
          : `Perfil cadastrado no Sonar IG (${dadoAtual.seguidores || "-"} seg).`;
    } else {
      document.getElementById("sonar-status").textContent = "Novo perfil";
      document.getElementById("sonar-meta").textContent =
        "Ainda nao esta na base. Clique em Aprovar, Convite + DM ou Reprovar para salvar.";
    }
  } catch {
    document.getElementById("sonar-status").textContent = "Offline";
    document.getElementById("sonar-meta").textContent = "Nao foi possivel conectar ao Sonar IG agora.";
  }
}

async function enviarDecisao(statusNovo, motivo = null) {
  if (!ultimoUserLido) return;
  const sessao = await obterSessao();
  if (!sessao || !sessao.access_token) {
    alert("Faca login clicando no icone da extensao Sonar IG primeiro.");
    return;
  }
  document.getElementById("sonar-status").textContent = "Salvando...";
  try {
    const resp = await fetch(
      `${API_URL}/api/influenciadoras/${sessao.org_id || "todas"}/decidir-por-username`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${sessao.access_token}`,
        },
        body: JSON.stringify({
          username: ultimoUserLido,
          status: statusNovo,
          motivo_descarte: motivo,
        }),
      }
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Falha ao salvar");
    dadoAtual = data.influenciadora || dadoAtual;
    document.getElementById("sonar-status").textContent = `${statusNovo} (salvo!)`;
    document.getElementById("sonar-meta").textContent = data.google_sheets_atualizado
      ? "Salvo no Sonar IG e atualizado na Planilha Google!"
      : "Salvo no Sonar IG com sucesso!";

    const autoPular = document.getElementById("sonar-auto-pular")?.checked;
    if (autoPular && proximaSugerida && proximaSugerida.username) {
      document.getElementById("sonar-meta").textContent += ` Abrindo @${proximaSugerida.username}...`;
      setTimeout(() => {
        window.location.href = `https://www.instagram.com/${proximaSugerida.username}/`;
      }, 800);
    }
  } catch (err) {
    document.getElementById("sonar-status").textContent = "Erro";
    document.getElementById("sonar-meta").textContent = String(err.message || err);
  }
}

setInterval(carregarPerfilAtual, 1200);
carregarPerfilAtual();
