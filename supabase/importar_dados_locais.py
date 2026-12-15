"""
Importa os dados locais existentes do Rastreador IG e das Influenciadoras
para o banco Supabase do Sonar IG (upsert seguro, sem duplicar registros).
"""
from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path
from dotenv import load_dotenv
from supabase import create_client

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / "backend" / ".env")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()

DIR_RASTREADOR = Path(r"C:\Users\Usuario\Documents\Rastreador-IG")
DIR_INFLU = Path(r"C:\Users\Usuario\Documents\Influenciadoras-Cheirin-Bao")


def ler_csv(caminho: Path) -> list[dict]:
    if not caminho.exists():
        return []
    texto = caminho.read_text(encoding="utf-8-sig", errors="replace")
    primeira = texto.split("\n", 1)[0]
    sep = ";" if primeira.count(";") >= primeira.count(",") else ","
    return list(csv.DictReader(texto.splitlines(keepends=True), delimiter=sep))


def limpar_user(val: str | None) -> str:
    if not val:
        return ""
    s = str(val).strip()
    m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", s, re.I)
    if m:
        s = m.group(1)
    s = s.lstrip("@").strip().strip("/").lower()
    if not s or " " in s or len(s) < 2 or len(s) > 60:
        return ""
    return s


def numero_int(val) -> int | None:
    if val is None:
        return None
    digs = re.sub(r"\D", "", str(val))
    return int(digs) if digs else None


def main() -> None:
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("Configure SUPABASE_URL e SUPABASE_SERVICE_ROLE_KEY em backend/.env")

    sb = create_client(SUPABASE_URL, SUPABASE_KEY)

    # Garante uma organizacao ativa (usa a primeira existente ou cria Agencia Interna)
    orgs = sb.table("organizacoes").select("id, nome").order("criado_em").limit(1).execute()
    if orgs.data:
        org_id = orgs.data[0]["id"]
        print(f"[OK] Usando organizacao existente: {orgs.data[0]['nome']} ({org_id})")
    else:
        criada = sb.table("organizacoes").insert({
            "nome": "Agencia Interna",
            "slug": "agencia-interna",
            "plano": "interno",
            "modulos_ativos": ["rastreador", "influenciadoras"],
        }).execute()
        org_id = criada.data[0]["id"]
        print(f"[OK] Criada organizacao inicial: Agencia Interna ({org_id})")

    # 1. Importar perfis.csv do Rastreador IG
    perfis_map: dict[str, dict] = {}
    for row in ler_csv(DIR_RASTREADOR / "perfis.csv"):
        norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        user = limpar_user(
            norm.get("instagram") or norm.get("perfil") or norm.get("username") or norm.get("@") or norm.get("arroba")
        )
        if not user:
            continue
        marca = norm.get("marca") or norm.get("nome") or norm.get("franquia") or norm.get("cliente") or None
        tipo_raw = (norm.get("tipo") or "marca").lower()
        tipo = "dono" if "dono" in tipo_raw or "socio" in tipo_raw else ("concorrente" if "conc" in tipo_raw else "marca")
        mon = (norm.get("monitorar") or "SIM").upper() != "NAO"
        perfis_map[user] = {
            "org_id": org_id,
            "username": user,
            "nome_marca": marca,
            "tipo": tipo,
            "monitorar": mon,
        }

    perfis_lista = list(perfis_map.values())
    for i in range(0, len(perfis_lista), 100):
        sb.table("perfis_monitorados").upsert(
            perfis_lista[i : i + 100], on_conflict="org_id,username"
        ).execute()
    print(f"[OK] Rastreador IG: {len(perfis_lista)} perfis importados para perfis_monitorados.")

    # 2. Importar base de Influenciadoras (referencia + ja chamadas + sugeridas + relatorios CSV)
    influs_map: dict[str, dict] = {}

    for row in ler_csv(DIR_INFLU / "base_influenciadoras_referencia.csv"):
        norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        user = limpar_user(
            norm.get("usuario") or norm.get("username") or norm.get("perfil") or norm.get("instagram") or norm.get("@")
        )
        if not user:
            continue
        influs_map[user] = {
            "org_id": org_id,
            "username": user,
            "nome": norm.get("nome") or None,
            "seguidores": numero_int(norm.get("seguidores")),
            "status": "visitou",
            "origem": norm.get("origem") or "referencia",
            "dados_extra": {
                "uf": norm.get("uf") or "",
                "unidade": norm.get("unidade") or "",
            },
        }

    for row in ler_csv(DIR_INFLU / "influenciadoras_ja_chamadas.csv"):
        norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        user = limpar_user(
            norm.get("usuario") or norm.get("username") or norm.get("perfil") or norm.get("instagram") or norm.get("@")
        )
        if not user:
            continue
        if user not in influs_map:
            influs_map[user] = {
                "org_id": org_id,
                "username": user,
                "nome": norm.get("nome") or None,
                "seguidores": numero_int(norm.get("seguidores")),
                "status": "convidada",
                "origem": "ja_chamada",
                "dados_extra": {
                    "estado": norm.get("estado") or "",
                    "unidade": norm.get("unidade") or "",
                },
            }

    arq_sug = DIR_INFLU / "influenciadoras_sugeridas.json"
    if arq_sug.exists():
        try:
            bruto = json.loads(arq_sug.read_text(encoding="utf-8"))
            lista_sug = bruto if isinstance(bruto, list) else (bruto.get("perfis") or bruto.get("sugeridas") or [])
            if isinstance(lista_sug, dict):
                lista_sug = list(lista_sug.values())
            for row in lista_sug:
                if isinstance(row, str):
                    user = limpar_user(row)
                    if user and user not in influs_map:
                        influs_map[user] = {
                            "org_id": org_id,
                            "username": user,
                            "status": "sugerida",
                            "origem": "hibrido",
                        }
                    continue
                if not isinstance(row, dict):
                    continue
                user = limpar_user(row.get("username") or row.get("usuario") or row.get("perfil") or row.get("arroba"))
                if not user:
                    continue
                nota = row.get("nota") or row.get("nota_ia") or row.get("score")
                try:
                    nota_int = max(0, min(100, int(round(float(nota))))) if nota is not None else None
                except Exception:
                    nota_int = None
                influs_map[user] = {
                    "org_id": org_id,
                    "username": user,
                    "nome": row.get("nome") or row.get("name"),
                    "seguidores": numero_int(row.get("seguidores") or row.get("followers")),
                    "mediana_views": numero_int(row.get("mediana_views") or row.get("views_mediana")),
                    "nota_ia": nota_int,
                    "justificativa_ia": row.get("justificativa") or row.get("motivo"),
                    "convite_sugerido": row.get("convite"),
                    "status": "sugerida",
                    "origem": "hibrido",
                }
        except Exception as exc:
            print(f"[AVISO] Falha ao ler influenciadoras_sugeridas.json: {exc}")

    # Enriquecer com relatorios CSV gerados em relatorios/influenciadoras-*.csv
    rel_dir = DIR_INFLU / "relatorios"
    if rel_dir.exists():
        for csv_arq in sorted(rel_dir.glob("influenciadoras-*.csv"))[-10:]:
            for row in ler_csv(csv_arq):
                norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                user = limpar_user(norm.get("perfil") or norm.get("usuario") or norm.get("username") or norm.get("link"))
                if not user:
                    continue
                nota_raw = numero_int(norm.get("nota (0 a 100)") or norm.get("nota"))
                nota_int = max(0, min(100, nota_raw)) if nota_raw is not None else None
                status_raw = (norm.get("status") or "").lower()
                if "aprov" in status_raw:
                    st = "aprovada"
                elif "descart" in status_raw or "recus" in status_raw:
                    st = "descartada"
                else:
                    st = influs_map.get(user, {}).get("status", "sugerida")
                influs_map[user] = {
                    **influs_map.get(user, {}),
                    "org_id": org_id,
                    "username": user,
                    "nome": norm.get("nome") or influs_map.get(user, {}).get("nome"),
                    "seguidores": numero_int(norm.get("seguidores")) or influs_map.get(user, {}).get("seguidores"),
                    "mediana_views": numero_int(norm.get("mediana views reels") or norm.get("mediana views")) or influs_map.get(user, {}).get("mediana_views"),
                    "nota_ia": nota_int if nota_int is not None else influs_map.get(user, {}).get("nota_ia"),
                    "justificativa_ia": norm.get("por que escolhi") or norm.get("justificativa") or influs_map.get(user, {}).get("justificativa_ia"),
                    "convite_sugerido": norm.get("convite pronto") or norm.get("convite") or influs_map.get(user, {}).get("convite_sugerido"),
                    "status": st,
                    "origem": "relatorio",
                }

    influs_lista = [
        {
            "org_id": item["org_id"],
            "username": item["username"],
            "nome": item.get("nome"),
            "seguidores": item.get("seguidores"),
            "mediana_views": item.get("mediana_views"),
            "nota_ia": item.get("nota_ia"),
            "justificativa_ia": item.get("justificativa_ia"),
            "convite_sugerido": item.get("convite_sugerido"),
            "status": item.get("status", "sugerida"),
            "origem": item.get("origem", "hibrido"),
            "dados_extra": item.get("dados_extra") or {},
        }
        for item in influs_map.values()
    ]
    for i in range(0, len(influs_lista), 100):
        sb.table("influenciadoras").upsert(
            influs_lista[i : i + 100], on_conflict="org_id,username"
        ).execute()
    print(f"[OK] Influenciadoras: {len(influs_lista)} perfis importados para influenciadoras.")


if __name__ == "__main__":
    main()
