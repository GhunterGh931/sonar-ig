const API_URL = "https://sonar-ig-backend.onrender.com";

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || msg.tipo !== "SONAR_API_CALL") return false;

  (async () => {
    try {
      const stored = await chrome.storage.local.get(["sonar_sessao"]);
      const sessao = stored.sonar_sessao || null;
      if (!sessao || !sessao.access_token) {
        sendResponse({ ok: false, status: 401, error: "Sem sessao autenticada na extensao." });
        return;
      }

      const headers = {
        "Content-Type": "application/json",
        Authorization: `Bearer ${sessao.access_token}`,
      };
      const resp = await fetch(`${API_URL}${msg.caminho}`, {
        method: msg.metodo || "GET",
        headers,
        body: msg.corpo ? JSON.stringify(msg.corpo) : undefined,
      });
      const data = await resp.json().catch(() => ({}));
      if (resp.status === 401) {
        await chrome.storage.local.remove(["sonar_sessao"]);
      }
      sendResponse({ ok: resp.ok, status: resp.status, data, error: data.detail || null });
    } catch (err) {
      sendResponse({ ok: false, status: 0, error: String(err?.message || err) });
    }
  })();

  return true;
});
