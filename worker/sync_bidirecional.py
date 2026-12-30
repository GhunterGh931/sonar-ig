"""
Sincronizacao bidirecional continua do Sonar IG:
  1) Site (Aprovada / Convidada / Reprovada / Visitou) -> Excel/CSV locais + Planilha Google
  2) Offline (Excel/CSV locais novos + mudancas reais na Planilha Google) -> Site (Backend/Supabase)
"""
from __future__ import annotations

import csv
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

from dotenv import dotenv_values
import httpx

try:
    import openpyxl
except ImportError:
    openpyxl = None


MAPA_SITE_PARA_PLANILHA = {
    "sugerida": "Avaliar",
    "aprovada": "Convidar",
    "convidada": "Aguardando resposta",
    "descartada": "Descartar",
    "visitou": "Concluido",
}

ESTADO_SYNC_PATH = Path.cwd() / "estado_sync_bidirecional.json"
USERNAME_IG_RE = re.compile(r"^[a-z0-9._]{2,60}$")


def _limpar_user(val: str | None) -> str:
    if not val:
        return ""
    s = str(val).strip()
    m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", s, re.I)
    if m:
        s = m.group(1)
    s = s.lstrip("@").strip().strip("/").lower()
    if not USERNAME_IG_RE.match(s):
        return ""
    return s


def _neutralizar_formula(val: Any) -> str:
    s = str(val or "")
    if not s:
        return ""
    ini = s.lstrip()
    if ini and ini[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{s}"
    return s


def _numero_int(val: Any) -> int | None:
    """
    Converte numeros brasileiros e abreviacoes de seguidores/notas sem distorcer decimais (B12):
    - '98,7' -> 99
    - '12.5 mil' / '12,5k' -> 12500
    - '1,2 mi' / '1.2m' -> 1200000
    - '12.345' -> 12345
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(round(val))

    s = str(val).strip().lower()
    if not s:
        return None

    mult = 1.0
    if re.search(r"\b(mi|milhao|milhoes)\b", s) or re.search(r"\d\s*m\b", s):
        mult = 1_000_000.0
    elif re.search(r"\b(mil)\b", s) or re.search(r"\d\s*k\b", s):
        mult = 1_000.0

    m_num = re.search(r"[-+]?\d[\d.,]*", s)
    if not m_num:
        return None
    num_txt = m_num.group(0).lstrip("+")
    if num_txt.startswith("-"):
        return None

    if mult > 1.0:
        # Com sufixo (12.5 mil / 12,5k), ponto ou virgula e separador decimal
        normalizado = num_txt.replace(",", ".")
        try:
            return int(round(float(normalizado) * mult))
        except ValueError:
            return None

    if "," in num_txt and "." in num_txt:
        # Ex: 1.234,56 -> 1234.56
        normalizado = num_txt.replace(".", "").replace(",", ".")
        try:
            return int(round(float(normalizado)))
        except ValueError:
            return None

    if "," in num_txt:
        # Ex: 98,7 -> 99; 12,500 (3 digitos exatos sem decimal comum? No BR virgula e decimal!)
        normalizado = num_txt.replace(",", ".")
        try:
            return int(round(float(normalizado)))
        except ValueError:
            return None

    if "." in num_txt:
        partes = num_txt.split(".")
        # No BR, 12.345 (grupos de 3 digitos) e milhar; 98.7 e decimal
        if len(partes) > 1 and all(len(p) == 3 for p in partes[1:]):
            return int("".join(partes))
        try:
            return int(round(float(num_txt)))
        except ValueError:
            return None

    return int(num_txt) if num_txt.isdigit() else None


def _status_planilha_para_site(texto: str) -> str | None:
    s = (texto or "").strip().lower()
    if not s or s == "avaliar":
        return "sugerida"
    if "convidar" in s or "aprov" in s:
        return "aprovada"
    if "aguardando" in s or "convidad" in s or "sem retorno" in s:
        return "convidada"
    if "descart" in s or "reprov" in s or "recus" in s:
        return "descartada"
    if "conclu" in s or "visita" in s or "visitou" in s:
        return "visitou"
    return None


def _ler_env_pasta(pasta: Path) -> dict[str, str]:
    arq = next((p for p in (pasta / ".env", pasta / ".env.txt") if p.exists()), None)
    if not arq:
        return {}
    for enc in ("utf-8", "cp1252"):
        try:
            return {
                k: (v or "").strip().strip('"').strip("'")
                for k, v in dotenv_values(arq, encoding=enc).items()
                if k
            }
        except UnicodeDecodeError:
            continue
    return {}


def _carregar_estado_sync() -> dict[str, Any]:
    padrao = {
        "mtimes_csv": {},
        "status_enviados_sheet": {},
        "status_gravados_excel": {},
        "ultimos_feedbacks_sheet": {},
    }
    if not ESTADO_SYNC_PATH.exists():
        return padrao
    try:
        lido = json.loads(ESTADO_SYNC_PATH.read_text(encoding="utf-8"))
        return {**padrao, **(lido if isinstance(lido, dict) else {})}
    except Exception:
        return padrao


def _salvar_estado_sync(estado: dict[str, Any]) -> None:
    try:
        ESTADO_SYNC_PATH.write_text(
            json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass


def _ler_csv(caminho: Path) -> list[dict[str, str]]:
    if not caminho.exists():
        return []
    texto = caminho.read_text(encoding="utf-8-sig", errors="replace")
    if not texto.strip():
        return []
    primeira = texto.split("\n", 1)[0]
    sep = ";" if primeira.count(";") >= primeira.count(",") else ","
    return list(csv.DictReader(texto.splitlines(keepends=True), delimiter=sep))


def _subir_offline_para_site(
    client: httpx.Client,
    api_url: str,
    headers: dict[str, str],
    org_id: str,
    pasta_influ: Path,
    estado: dict[str, Any],
    log_fn,
    lido_em: str | None = None,
) -> int:
    itens_map: dict[str, dict[str, Any]] = {}
    rel_dir = pasta_influ / "relatorios"
    mtimes_antigos: dict[str, float] = estado.setdefault("mtimes_csv", {})
    ultimos_fb: dict[str, str] = estado.setdefault("ultimos_feedbacks_sheet", {})
    arquivos_alterados = 0

    if rel_dir.exists():
        for csv_arq in sorted(rel_dir.glob("influenciadoras-*.csv"), key=lambda p: p.stat().st_mtime)[-15:]:
            mtime = round(csv_arq.stat().st_mtime, 2)
            chave = str(csv_arq.name)
            if mtimes_antigos.get(chave) == mtime:
                continue
            arquivos_alterados += 1
            for row in _ler_csv(csv_arq):
                norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                user = _limpar_user(
                    norm.get("perfil") or norm.get("usuario") or norm.get("username") or norm.get("link")
                )
                if not user:
                    continue
                nota_raw = _numero_int(norm.get("nota (0 a 100)") or norm.get("nota"))
                nota_int = max(0, min(100, nota_raw)) if nota_raw is not None else None
                st = _status_planilha_para_site(norm.get("status") or "")
                itens_map[user] = {
                    "username": user,
                    "nome": norm.get("nome") or None,
                    "seguidores": _numero_int(norm.get("seguidores")),
                    "mediana_views": _numero_int(
                        norm.get("mediana views reels") or norm.get("views medianas dos reels") or norm.get("mediana views")
                    ),
                    "nota_ia": nota_int,
                    "justificativa_ia": norm.get("por que escolhi") or norm.get("justificativa") or None,
                    "convite_sugerido": norm.get("convite pronto") or norm.get("convite") or None,
                    "status": st,
                    "motivo_descarte": norm.get("motivo do descarte") or None,
                    "origem": "excel_local",
                }
            mtimes_antigos[chave] = mtime

    cfg_env = _ler_env_pasta(pasta_influ)
    gs_url = cfg_env.get("GSHEET_WEBAPP_URL", "").strip()
    gs_key = cfg_env.get("GSHEET_WEBAPP_KEY", "").strip()
    if gs_url and gs_key:
        try:
            r = client.get(
                gs_url,
                params={"key": gs_key, "action": "ler"},
                timeout=35.0,
                follow_redirects=True,
            )
            if r.status_code == 200:
                dados = r.json()
                if dados.get("ok"):
                    fbs = dados.get("feedbacks") or {}
                    for lista_fb in (fbs.get("aprovadas") or [], fbs.get("descartadas") or []):
                        for fb in lista_fb:
                            u = _limpar_user(fb.get("usuario"))
                            st = _status_planilha_para_site(fb.get("status") or "")
                            if not u or not st:
                                continue
                            motivo_fb = fb.get("motivo") or ""
                            assinatura_fb = f"{st}|{motivo_fb}"
                            # Aplica apenas feedbacks que MUDARAM na planilha desde a ultima leitura (M13)
                            if ultimos_fb.get(u) == assinatura_fb:
                                continue
                            ultimos_fb[u] = assinatura_fb
                            itens_map[u] = {
                                **itens_map.get(u, {}),
                                "username": u,
                                "status": st,
                                "motivo_descarte": motivo_fb or itens_map.get(u, {}).get("motivo_descarte"),
                                "origem": "google_sheets",
                            }
        except Exception as exc:
            log_fn(f"[sync] aviso ao ler Google Sheets: {exc}")

    if not itens_map:
        return 0

    lista = list(itens_map.values())
    salvos_total = 0
    for i in range(0, len(lista), 80):
        resp = client.post(
            f"{api_url}/api/worker/resultados/influenciadoras",
            json={"org_id": org_id, "lido_em": lido_em, "itens": lista[i : i + 80]},
            headers=headers,
            timeout=45.0,
        )
        resp.raise_for_status()
        salvos_total += int((resp.json() or {}).get("salvos", 0))

    if arquivos_alterados:
        log_fn(f"[sync] Offline -> Site: {arquivos_alterados} arquivo(s) CSV/Excel e {salvos_total} perfil(is) sincronizados.")
    return salvos_total


def _atualizar_excel_e_csv_locais(
    pasta_influ: Path,
    itens_site: list[dict[str, Any]],
    estado: dict[str, Any],
    log_fn,
) -> int:
    rel_dir = pasta_influ / "relatorios"
    if not rel_dir.exists() or not itens_site:
        return 0

    mapa_decisoes: dict[str, dict[str, Any]] = {}
    for item in itens_site:
        u = _limpar_user(item.get("username"))
        st = item.get("status") or "sugerida"
        if u and st in ("aprovada", "convidada", "descartada", "visitou"):
            mapa_decisoes[u] = item

    if not mapa_decisoes:
        return 0

    gravados_cache: dict[str, str] = estado.setdefault("status_gravados_excel", {})
    pendentes_gravar = {
        u: it
        for u, it in mapa_decisoes.items()
        if gravados_cache.get(u) != f"{it.get('status')}|{it.get('motivo_descarte') or ''}"
    }
    if not pendentes_gravar:
        return 0

    alteracoes = 0
    hoje_br = datetime.now().strftime("%d/%m/%Y")

    if openpyxl is not None:
        for xlsx_arq in sorted(rel_dir.glob("influenciadoras-*.xlsx"), key=lambda p: p.stat().st_mtime)[-10:]:
            try:
                wb = openpyxl.load_workbook(xlsx_arq)
                ws = wb.active
                cab = [str(c.value or "").strip().lower() for c in ws[1]]
                col_perfil = next((i + 1 for i, c in enumerate(cab) if c in ("perfil", "usuario", "username")), None)
                col_status = next((i + 1 for i, c in enumerate(cab) if c == "status"), None)
                col_motivo = next((i + 1 for i, c in enumerate(cab) if "motivo" in c), None)
                col_data_conv = next((i + 1 for i, c in enumerate(cab) if "data do convite" in c), None)
                if not col_perfil or not col_status:
                    wb.close()
                    continue

                mudou_arq = False
                for r in range(2, ws.max_row + 1):
                    u = _limpar_user(ws.cell(r, col_perfil).value)
                    if u in pendentes_gravar:
                        it = pendentes_gravar[u]
                        novo_st = MAPA_SITE_PARA_PLANILHA.get(it["status"], "Avaliar")
                        if str(ws.cell(r, col_status).value or "").strip() != novo_st:
                            ws.cell(r, col_status).value = novo_st
                            mudou_arq = True
                            alteracoes += 1
                        if col_motivo and it.get("motivo_descarte"):
                            ws.cell(r, col_motivo).value = _neutralizar_formula(it["motivo_descarte"])
                            mudou_arq = True
                        if col_data_conv and it["status"] == "convidada" and not ws.cell(r, col_data_conv).value:
                            ws.cell(r, col_data_conv).value = hoje_br
                            mudou_arq = True
                if mudou_arq:
                    wb.save(xlsx_arq)
                wb.close()
            except Exception as exc:
                log_fn(f"[sync] aviso ao atualizar Excel {xlsx_arq.name}: {exc}")

    for csv_arq in sorted(rel_dir.glob("influenciadoras-*.csv"), key=lambda p: p.stat().st_mtime)[-10:]:
        try:
            texto = csv_arq.read_text(encoding="utf-8-sig", errors="replace")
            if not texto.strip():
                continue
            primeira = texto.split("\n", 1)[0]
            sep = ";" if primeira.count(";") >= primeira.count(",") else ","
            reader = csv.DictReader(texto.splitlines(keepends=True), delimiter=sep)
            fieldnames = reader.fieldnames or []
            linhas = list(reader)
            col_perfil = next((c for c in fieldnames if c.strip().lower() in ("perfil", "usuario", "username")), None)
            col_status = next((c for c in fieldnames if c.strip().lower() == "status"), None)
            col_motivo = next((c for c in fieldnames if "motivo" in c.strip().lower()), None)
            if not col_perfil or not col_status:
                continue

            mudou_csv = False
            for row in linhas:
                u = _limpar_user(row.get(col_perfil))
                if u in pendentes_gravar:
                    it = pendentes_gravar[u]
                    novo_st = MAPA_SITE_PARA_PLANILHA.get(it["status"], "Avaliar")
                    if (row.get(col_status) or "").strip() != novo_st:
                        row[col_status] = novo_st
                        mudou_csv = True
                    if col_motivo and it.get("motivo_descarte"):
                        row[col_motivo] = _neutralizar_formula(it["motivo_descarte"])
                        mudou_csv = True
            if mudou_csv:
                with csv_arq.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames, delimiter=sep)
                    writer.writeheader()
                    writer.writerows(linhas)
                estado.setdefault("mtimes_csv", {})[csv_arq.name] = round(csv_arq.stat().st_mtime, 2)
        except Exception as exc:
            log_fn(f"[sync] aviso ao atualizar CSV {csv_arq.name}: {exc}")

    for u, it in pendentes_gravar.items():
        gravados_cache[u] = f"{it.get('status')}|{it.get('motivo_descarte') or ''}"

    if alteracoes:
        log_fn(f"[sync] Site -> Excel local: {alteracoes} status atualizado(s) nos relatorios.")
    return alteracoes


def _enviar_decisoes_site_para_google_sheet(
    client: httpx.Client,
    pasta_influ: Path,
    itens_site: list[dict[str, Any]],
    estado: dict[str, Any],
    log_fn,
) -> int:
    cfg_env = _ler_env_pasta(pasta_influ)
    gs_url = cfg_env.get("GSHEET_WEBAPP_URL", "").strip()
    gs_key = cfg_env.get("GSHEET_WEBAPP_KEY", "").strip()
    if not gs_url or not gs_key or not itens_site:
        return 0

    enviados_cache: dict[str, str] = estado.setdefault("status_enviados_sheet", {})
    ultimos_fb: dict[str, str] = estado.setdefault("ultimos_feedbacks_sheet", {})
    lote = []
    hoje_br = datetime.now().strftime("%d/%m/%Y")

    for it in itens_site:
        u = _limpar_user(it.get("username"))
        st = it.get("status") or "sugerida"
        origem = (it.get("origem") or "").strip().lower()
        if origem in ("referencia", "ja_chamada", "ambas", "gsheet_visita", "onedrive"):
            continue
        if not u or st not in ("aprovada", "convidada", "descartada"):
            continue
        assinatura = f"{st}|{it.get('motivo_descarte') or ''}"
        if enviados_cache.get(u) == assinatura:
            continue
        lote.append(
            {
                "Status": MAPA_SITE_PARA_PLANILHA.get(st, "Avaliar"),
                "Motivo do descarte": _neutralizar_formula(it.get("motivo_descarte") or ""),
                "Perfil": f"@{u}",
                "Nome": _neutralizar_formula(it.get("nome") or ""),
                "Link": f"https://instagram.com/{u}",
                "Seguidores": it.get("seguidores") or "",
                "Views medianas dos Reels": it.get("mediana_views") or "",
                "Nota (0 a 100)": it.get("nota_ia") if it.get("nota_ia") is not None else "",
                "Por que escolhi": _neutralizar_formula(it.get("justificativa_ia") or ""),
                "Convite pronto": _neutralizar_formula(it.get("convite_sugerido") or ""),
                "Data do convite": hoje_br if st == "convidada" else "",
                "_u": u,
                "_sig": assinatura,
            }
        )

    if not lote:
        return 0

    total_enviado = 0
    for i in range(0, len(lote), 25):
        bloco = lote[i : i + 25]
        payload = [{k: v for k, v in item.items() if not k.startswith("_")} for item in bloco]
        try:
            r = client.post(
                gs_url,
                json={"key": gs_key, "atualizar_existente": True, "itens": payload},
                timeout=45.0,
                follow_redirects=True,
            )
            if r.status_code == 200 and (r.json() or {}).get("ok") is True:
                for item in bloco:
                    enviados_cache[item["_u"]] = item["_sig"]
                    ultimos_fb[item["_u"]] = item["_sig"]
                total_enviado += len(bloco)
        except Exception as exc:
            log_fn(f"[sync] aviso ao enviar decisoes para Google Sheets: {exc}")
            break

    if total_enviado:
        log_fn(f"[sync] Site -> Google Sheets: {total_enviado} perfil(is) atualizado(s) na planilha oficial.")
    return total_enviado


def ciclo_sync_bidirecional(
    client: httpx.Client,
    api_url: str,
    headers: dict[str, str],
    org_id: str | None,
    pasta_influ: Path | None,
    log_fn,
) -> None:
    if not pasta_influ or not pasta_influ.exists() or not org_id or org_id == "todas":
        return

    estado = _carregar_estado_sync()
    try:
        r = client.get(
            f"{api_url}/api/worker/influenciadoras-estado",
            params={"org_id": org_id},
            headers=headers,
            timeout=45.0,
        )
        r.raise_for_status()
        dados_site = r.json() or {}
        org_real = dados_site.get("org_id") or org_id
        lido_em = dados_site.get("lido_em")
        itens_site = dados_site.get("itens") or []

        _atualizar_excel_e_csv_locais(pasta_influ, itens_site, estado, log_fn)
        _enviar_decisoes_site_para_google_sheet(client, pasta_influ, itens_site, estado, log_fn)
        _subir_offline_para_site(
            client, api_url, headers, org_real, pasta_influ, estado, log_fn, lido_em=lido_em
        )
    except Exception as exc:
        log_fn(f"[sync] erro no ciclo bidirecional: {exc}")
    finally:
        _salvar_estado_sync(estado)
