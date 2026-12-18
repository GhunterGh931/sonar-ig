import csv
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import threading
import time
from typing import Any

import httpx
from dotenv import load_dotenv

import sync_bidirecional

load_dotenv(Path.cwd() / ".env")
load_dotenv()

API_URL = os.getenv("SONAR_API_URL", "http://127.0.0.1:8000").rstrip("/")
WORKER_TOKEN = os.getenv("SONAR_WORKER_TOKEN", "").strip()
WORKER_ID = os.getenv("SONAR_WORKER_ID", f"worker-{socket.gethostname().lower()}")
ORG_ID = os.getenv("SONAR_ORG_ID", "").strip() or None
POLL_INTERVAL = max(5, int(os.getenv("SONAR_POLL_INTERVAL", "10")))
DIR_RASTREADOR = os.getenv("SONAR_DIR_RASTREADOR", "").strip()
DIR_INFLUENCIADORAS = os.getenv("SONAR_DIR_INFLUENCIADORAS", "").strip()

LOG_PRIVADO = Path.cwd() / "worker_interno.log"


def _registrar_log_interno(mensagem: str) -> None:
    try:
        with LOG_PRIVADO.open("a", encoding="utf-8") as arq:
            arq.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {mensagem}\n")
    except Exception:
        pass


def headers() -> dict[str, str]:
    return {"X-Worker-Token": WORKER_TOKEN}


def _post_com_retry(
    client: httpx.Client,
    url: str,
    *,
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    tentativas: int = 4,
) -> httpx.Response:
    ultimo_erro: Exception | None = None
    for i in range(tentativas):
        try:
            resp = client.post(
                url,
                json=json_body,
                params=params,
                headers=headers(),
                timeout=60.0,
            )
            resp.raise_for_status()
            return resp
        except Exception as exc:
            ultimo_erro = exc
            if i < tentativas - 1:
                time.sleep(5 * (i + 1))
    assert ultimo_erro is not None
    raise ultimo_erro


def enviar_heartbeat(client: httpx.Client, status_atual: str = "online") -> None:
    payload = {
        "worker_id": WORKER_ID,
        "org_id": ORG_ID,
        "nome_maquina": socket.gethostname(),
        "sistema_operacional": f"{platform.system()} {platform.release()}",
        "status": status_atual,
        "detalhes": {"versao_worker": "0.3.0"},
    }
    try:
        client.post(
            f"{API_URL}/api/worker/heartbeat",
            json=payload,
            headers=headers(),
            timeout=30.0,
        )
    except Exception as exc:
        _registrar_log_interno(f"heartbeat erro: {exc}")


def _sanitizar_linha_publica(linha: str) -> str:
    txt = re.sub(r"[A-Za-z]:\\[^\s'\"]+", "[local]", linha)
    txt = re.sub(r"\b[\w\-]+\.py\b", "[motor]", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:180]


def _extrair_arrobas(linha: str) -> list[str]:
    achados = re.findall(r"@([A-Za-z0-9._]{2,40})", linha)
    ignorados = {"gmail.com", "hotmail.com", "outlook.com", "yahoo.com"}
    saida = []
    for u in achados:
        ul = u.strip(".").lower()
        if ul and ul not in ignorados and not ul.endswith(".com"):
            saida.append(ul)
    return saida


def _enviar_progresso(
    client: httpx.Client,
    tarefa_id: int | None,
    progresso: int,
    resumo: str,
    resultado: dict[str, Any],
) -> bool:
    if not tarefa_id:
        return False
    try:
        resp = client.post(
            f"{API_URL}/api/worker/tarefas/{tarefa_id}/progresso",
            json={
                "progresso": max(1, min(99, progresso)),
                "log_resumo": resumo[:200],
                "resultado": resultado,
            },
            headers=headers(),
            timeout=20.0,
        )
        if resp.ok:
            return bool((resp.json() or {}).get("cancelar", False))
    except Exception:
        pass
    return False


def _rodar_processo(
    client: httpx.Client,
    args: list[str],
    cwd: Path,
    timeout_seg: int | None = None,
    tarefa_id: int | None = None,
) -> tuple[int, dict[str, Any]]:
    env = os.environ.copy()
    env["PAINEL_IG"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    parar_ping = threading.Event()
    perfis_vistos: list[str] = []
    eventos: list[str] = []
    estado = {"perfil_atual": "", "etapa": "Iniciando execucao...", "progresso": 8}

    def _manter_vivo() -> None:
        while not parar_ping.wait(45):
            enviar_heartbeat(client, "ocupado")

    t_ping = threading.Thread(target=_manter_vivo, daemon=True)
    t_ping.start()

    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen(
        args,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=creationflags,
    )

    inicio = time.time()
    ultimo_envio = 0.0
    linhas_log: list[str] = []

    try:
        assert proc.stdout is not None
        for linha_bruta in proc.stdout:
            if timeout_seg and (time.time() - inicio > timeout_seg):
                proc.kill()
                raise subprocess.TimeoutExpired(args, timeout_seg)

            linha = linha_bruta.strip()
            if not linha:
                continue

            linhas_log.append(linha)
            if len(linhas_log) > 200:
                linhas_log = linhas_log[-200:]

            limpa = _sanitizar_linha_publica(linha)
            for u in _extrair_arrobas(linha):
                estado["perfil_atual"] = u
                if u not in perfis_vistos:
                    perfis_vistos.append(u)
                    if len(perfis_vistos) > 40:
                        perfis_vistos = perfis_vistos[-40:]

            if limpa and not limpa.startswith("==="):
                estado["etapa"] = limpa
                eventos.append(limpa)
                if len(eventos) > 12:
                    eventos = eventos[-12:]

            # Estimativa suave de progresso baseada em perfis vistos/etapas
            estado["progresso"] = min(92, 10 + len(perfis_vistos) * 5 + len(eventos))

            agora = time.time()
            if agora - ultimo_envio >= 3.0:
                ultimo_envio = agora
                resumo = (
                    f"Analisando @{estado['perfil_atual']} ({len(perfis_vistos)} vistos)"
                    if estado["perfil_atual"]
                    else estado["etapa"]
                )
                cancelar = _enviar_progresso(
                    client,
                    tarefa_id,
                    estado["progresso"],
                    resumo,
                    {
                        "perfil_atual": estado["perfil_atual"],
                        "etapa_atual": estado["etapa"],
                        "perfis_vistos": perfis_vistos,
                        "eventos": eventos,
                    },
                )
                if cancelar:
                    _registrar_log_interno(f"Tarefa #{tarefa_id} cancelada pelo usuario.")
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    break

        codigo = proc.wait(timeout=30)
    finally:
        parar_ping.set()

    if linhas_log:
        _registrar_log_interno(f"SAIDA ({cwd.name}):\n" + "\n".join(linhas_log[-60:]))

    resumo_final = {
        "perfil_atual": estado["perfil_atual"],
        "etapa_atual": estado["etapa"],
        "perfis_vistos": perfis_vistos,
        "eventos": eventos,
    }
    return codigo, resumo_final


def _numero_int(val: Any) -> int | None:
    if val is None:
        return None
    digs = re.sub(r"\D", "", str(val))
    return int(digs) if digs else None


def _limpar_user(val: str | None) -> str:
    if not val:
        return ""
    s = str(val).strip()
    m = re.search(r"instagram\.com/([A-Za-z0-9._]+)", s, re.I)
    if m:
        s = m.group(1)
    return s.lstrip("@").strip().strip("/").lower()


def _sincronizar_influenciadoras(
    client: httpx.Client, org_id: str, pasta: Path
) -> int:
    rel_dir = pasta / "relatorios"
    itens_map: dict[str, dict[str, Any]] = {}

    if rel_dir.exists():
        csvs = sorted(rel_dir.glob("influenciadoras-*.csv"), key=lambda p: p.stat().st_mtime)
        if csvs:
            ultimo_csv = csvs[-1]
            try:
                texto = ultimo_csv.read_text(encoding="utf-8-sig", errors="replace")
                primeira = texto.split("\n", 1)[0]
                sep = ";" if primeira.count(";") >= primeira.count(",") else ","
                for row in csv.DictReader(texto.splitlines(keepends=True), delimiter=sep):
                    norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                    user = _limpar_user(
                        norm.get("perfil") or norm.get("usuario") or norm.get("username") or norm.get("link")
                    )
                    if not user:
                        continue
                    nota_raw = _numero_int(norm.get("nota (0 a 100)") or norm.get("nota"))
                    nota_int = max(0, min(100, nota_raw)) if nota_raw is not None else None
                    itens_map[user] = {
                        "username": user,
                        "nome": norm.get("nome") or None,
                        "seguidores": _numero_int(norm.get("seguidores")),
                        "mediana_views": _numero_int(norm.get("mediana views reels") or norm.get("mediana views")),
                        "nota_ia": nota_int,
                        "justificativa_ia": norm.get("por que escolhi") or norm.get("justificativa") or None,
                        "convite_sugerido": norm.get("convite pronto") or norm.get("convite") or None,
                        "origem": "hibrido",
                    }
            except Exception as exc:
                _registrar_log_interno(f"falha ao ler CSV de influenciadoras: {exc}")

    itens = list(itens_map.values())
    if not itens:
        return 0

    resp = _post_com_retry(
        client,
        f"{API_URL}/api/worker/resultados/influenciadoras",
        json_body={"org_id": org_id, "itens": itens},
    )
    return int((resp.json() or {}).get("salvos", 0))


def executar_tarefa(
    client: httpx.Client, tarefa: dict[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    modulo = tarefa.get("modulo")
    tipo = tarefa.get("tipo_tarefa")
    org_id = tarefa.get("org_id")
    python_exec = "python"

    _registrar_log_interno(f"Iniciando tarefa #{tarefa.get('id')} ({modulo} / {tipo})")

    try:
        parametros = tarefa.get("parametros") or {}

        if modulo == "rastreador":
            pasta = Path(DIR_RASTREADOR) if DIR_RASTREADOR else None
            if not pasta or not (pasta / "rastreador.py").exists():
                return (
                    "erro",
                    "Modulo de monitoramento indisponivel neste servidor.",
                    {},
                )
            if tipo == "rodada_fds":
                cmd = [python_exec, "rastreador.py", "--agendado", "--fim-de-semana"]
                ok_msg = "Rodada com fim de semana (74h) concluida com sucesso."
            elif tipo == "teste_5_perfis":
                cmd = [python_exec, "rastreador.py", "--agendado", "--teste", "5"]
                ok_msg = "Teste rapido (5 perfis) concluido com sucesso."
            elif tipo == "carrossel_aprovados":
                cmd = [python_exec, "vigiar_aprovados.py"]
                ok_msg = "Processamento de carrosseis aprovados concluido."
            elif tipo == "analisar_ajustes":
                cmd = [python_exec, "vigiar_aprovados.py", "--so-ajustes"]
                ok_msg = "Analise de comentarios de ajuste concluida."
            elif tipo == "panorama_alunos":
                cmd = [python_exec, "panorama_alunos.py"]
                ok_msg = "Panorama dos alunos concluido com sucesso."
            else:
                cmd = [python_exec, "rastreador.py", "--agendado"]
                ok_msg = "Rodada completa de monitoramento concluida com sucesso."

            codigo, detalhe_exec = _rodar_processo(
                client,
                cmd,
                pasta,
                timeout_seg=None,
                tarefa_id=tarefa.get("id"),
            )
            if codigo == 0:
                return ("concluida", ok_msg, {"modulo": modulo, "tipo": tipo, **detalhe_exec})
            return (
                "erro",
                "A operacao de monitoramento foi interrompida antes do fim.",
                {"modulo": modulo, "tipo": tipo, **detalhe_exec},
            )

        if modulo == "influenciadoras":
            pasta = Path(DIR_INFLUENCIADORAS) if DIR_INFLUENCIADORAS else None
            if not pasta or not (pasta / "buscar_influenciadoras.py").exists():
                return (
                    "erro",
                    "Modulo de influenciadoras indisponivel neste servidor.",
                    {},
                )
            if tipo == "treinar_padrao":
                cmd = [python_exec, "buscar_influenciadoras.py", "--sem-pausa", "--apenas-aprender"]
                ok_msg = "Padrao de IA atualizado com sucesso."
            elif tipo == "treinar_planilha":
                cmd = [python_exec, "agente_aprendiz.py", "--sincronizar-planilha"]
                ok_msg = "Treinamento com a planilha sincronizado com sucesso."
            elif tipo == "enviar_gsheet":
                cmd = [python_exec, "google_sheets_sync.py", "--enviar-hoje"]
                ok_msg = "Perfis aprovados de hoje enviados para a planilha."
            elif tipo == "ensinar_referencias":
                cmd = [python_exec, "agente_aprendiz.py"]
                boas = [x.strip() for x in str(parametros.get("boas") or "").replace(",", "\n").splitlines() if x.strip()]
                ruins = [x.strip() for x in str(parametros.get("ruins") or "").replace(",", "\n").splitlines() if x.strip()]
                if boas:
                    cmd.extend(["--boa", *boas])
                if ruins:
                    cmd.extend(["--ruim", *ruins])
                if (parametros.get("obs") or "").strip():
                    cmd.extend(["--obs", str(parametros["obs"]).strip()])
                if (parametros.get("melhoria") or "").strip():
                    cmd.extend(["--melhoria", str(parametros["melhoria"]).strip()])
                ok_msg = "Referencias e regras ensinadas a IA com sucesso."
            elif tipo == "avaliar_candidatas":
                linhas = [x.strip() for x in str(parametros.get("lista") or "").splitlines() if x.strip()]
                (pasta / "candidatas.txt").write_text("\n".join(linhas) + "\n", encoding="utf-8")
                cmd = [
                    python_exec,
                    "buscar_influenciadoras.py",
                    "--sem-pausa",
                    "--modo",
                    "hibrido",
                    "--por-hora",
                    "10",
                    "--candidatas",
                    "candidatas.txt",
                ]
                if parametros.get("ignorar_horario"):
                    cmd.append("--ignorar-horario")
                ok_msg = "Avaliacao da lista de candidatas concluida."
            elif tipo == "busca_personalizada":
                modo = parametros.get("modo") or "hibrido"
                qtd = str(int(parametros.get("quantidade") or 10))
                max_p = str(int(parametros.get("max_perfis") or 10))
                cmd = [
                    python_exec,
                    "buscar_influenciadoras.py",
                    "--sem-pausa",
                    "--modo",
                    modo,
                    "--quantidade",
                    qtd,
                    "--por-hora",
                    "10",
                    "--max-perfis",
                    max_p,
                ]
                if parametros.get("sem_ia"):
                    cmd.append("--sem-ia")
                if parametros.get("ignorar_horario"):
                    cmd.append("--ignorar-horario")
                ok_msg = "Busca personalizada concluida com sucesso."
            else:
                cmd = [
                    python_exec,
                    "buscar_influenciadoras.py",
                    "--sem-pausa",
                    "--modo",
                    "hibrido",
                    "--por-hora",
                    "10",
                    "--quantidade",
                    "10",
                ]
                ok_msg = "Busca hibrida concluida com sucesso."

            codigo, detalhe_exec = _rodar_processo(
                client,
                cmd,
                pasta,
                timeout_seg=None,
                tarefa_id=tarefa.get("id"),
            )
            salvos = _sincronizar_influenciadoras(client, org_id, pasta) if org_id else 0
            if codigo == 0:
                resumo = f"{ok_msg} ({salvos} perfis sincronizados)." if salvos else ok_msg
                return (
                    "concluida",
                    resumo,
                    {"modulo": modulo, "tipo": tipo, "salvos": salvos, **detalhe_exec},
                )
            return (
                "erro",
                "A operacao de influenciadoras foi pausada ou interrompida.",
                {"modulo": modulo, "tipo": tipo, "salvos": salvos, **detalhe_exec},
            )

        return ("erro", "Tipo de operacao nao suportado.", {})
    except subprocess.TimeoutExpired:
        _registrar_log_interno(f"Timeout na tarefa #{tarefa.get('id')}")
        return ("erro", "A operacao excedeu o tempo limite configurado.", {})
    except Exception as exc:
        _registrar_log_interno(f"Excecao na tarefa #{tarefa.get('id')}: {exc}")
        return ("erro", "Falha interna ao processar a solicitacao.", {})


def loop_principal() -> None:
    if not WORKER_TOKEN:
        _registrar_log_interno("SONAR_WORKER_TOKEN ausente no .env")
        return

    _registrar_log_interno(f"Worker '{WORKER_ID}' iniciado em {API_URL}")
    ultimo_sync_bi = 0.0
    pasta_influ = Path(DIR_INFLUENCIADORAS) if DIR_INFLUENCIADORAS else None

    with httpx.Client(timeout=60.0) as client:
        while True:
            try:
                enviar_heartbeat(client, "online")

                # Sincronizacao bidirecional continua (Excel/CSV + Google Sheets <-> Site) a cada 60s
                if pasta_influ and (time.time() - ultimo_sync_bi >= 60):
                    ultimo_sync_bi = time.time()
                    sync_bidirecional.ciclo_sync_bidirecional(
                        client, API_URL, headers(), ORG_ID, pasta_influ, _registrar_log_interno
                    )

                resp = _post_com_retry(
                    client,
                    f"{API_URL}/api/worker/proxima-tarefa",
                    params={"worker_id": WORKER_ID},
                    tentativas=2,
                )
                tarefa = (resp.json() or {}).get("tarefa")

                if tarefa:
                    enviar_heartbeat(client, "ocupado")
                    status_final, resumo, resultado = executar_tarefa(client, tarefa)
                    _post_com_retry(
                        client,
                        f"{API_URL}/api/worker/tarefas/{tarefa['id']}/concluir",
                        json_body={
                            "status": status_final,
                            "progresso": 100 if status_final == "concluida" else 0,
                            "log_resumo": resumo,
                            "resultado": resultado,
                        },
                        tentativas=4,
                    )
                    if pasta_influ:
                        sync_bidirecional.ciclo_sync_bidirecional(
                            client, API_URL, headers(), ORG_ID, pasta_influ, _registrar_log_interno
                        )
                        ultimo_sync_bi = time.time()
                    enviar_heartbeat(client, "online")
                else:
                    time.sleep(POLL_INTERVAL)
            except KeyboardInterrupt:
                enviar_heartbeat(client, "offline")
                break
            except Exception as exc:
                _registrar_log_interno(f"Erro no ciclo: {exc}")
                time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    loop_principal()
