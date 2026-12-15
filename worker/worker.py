import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time
from typing import Any

import httpx
from dotenv import load_dotenv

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


def enviar_heartbeat(client: httpx.Client, status_atual: str = "online") -> None:
    payload = {
        "worker_id": WORKER_ID,
        "org_id": ORG_ID,
        "nome_maquina": socket.gethostname(),
        "sistema_operacional": f"{platform.system()} {platform.release()}",
        "status": status_atual,
        "detalhes": {"versao_worker": "0.2.0"},
    }
    try:
        client.post(f"{API_URL}/api/worker/heartbeat", json=payload, headers=headers())
    except Exception as exc:
        _registrar_log_interno(f"heartbeat erro: {exc}")


def _rodar_processo(args: list[str], cwd: Path, timeout_seg: int = 1800) -> int:
    env = os.environ.copy()
    env["PAINEL_IG"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seg,
        creationflags=creationflags,
    )
    if proc.stdout:
        _registrar_log_interno(f"STDOUT ({cwd.name}):\n{proc.stdout[-2500:]}")
    if proc.stderr:
        _registrar_log_interno(f"STDERR ({cwd.name}):\n{proc.stderr[-1500:]}")
    return proc.returncode


def _sincronizar_influenciadoras(
    client: httpx.Client, org_id: str, pasta: Path
) -> int:
    arq_json = pasta / "influenciadoras_sugeridas.json"
    if not arq_json.exists():
        return 0
    try:
        bruto = json.loads(arq_json.read_text(encoding="utf-8"))
    except Exception as exc:
        _registrar_log_interno(f"falha ao ler JSON de influenciadoras: {exc}")
        return 0

    lista = bruto if isinstance(bruto, list) else bruto.get("perfis", [])
    itens = []
    for row in lista[-50:]:
        if not isinstance(row, dict):
            continue
        user = (row.get("username") or row.get("usuario") or row.get("arroba") or "").strip().lstrip("@")
        if not user:
            continue
        nota = row.get("nota") or row.get("nota_ia") or row.get("score")
        try:
            nota_int = max(0, min(100, int(round(float(nota))))) if nota is not None else None
        except Exception:
            nota_int = None
        itens.append(
            {
                "username": user,
                "nome": row.get("nome") or row.get("name"),
                "seguidores": row.get("seguidores") or row.get("followers"),
                "mediana_views": row.get("mediana_views") or row.get("views_mediana"),
                "nota_ia": nota_int,
                "justificativa_ia": row.get("justificativa") or row.get("motivo"),
                "convite_sugerido": row.get("convite"),
                "origem": "hibrido",
            }
        )

    if not itens:
        return 0

    resp = client.post(
        f"{API_URL}/api/worker/resultados/influenciadoras",
        json={"org_id": org_id, "itens": itens},
        headers=headers(),
    )
    resp.raise_for_status()
    return int((resp.json() or {}).get("salvos", 0))


def executar_tarefa(
    client: httpx.Client, tarefa: dict[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    modulo = tarefa.get("modulo")
    tipo = tarefa.get("tipo_tarefa")
    org_id = tarefa.get("org_id")
    python_exec = sys.executable if not getattr(sys, "frozen", False) else "python"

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

            codigo = _rodar_processo(cmd, pasta, timeout_seg=7200 if tipo == "panorama_alunos" else 1800)
            if codigo == 0:
                return ("concluida", ok_msg, {"modulo": modulo, "tipo": tipo})
            return (
                "erro",
                "A operacao de monitoramento foi interrompida antes do fim.",
                {"modulo": modulo, "tipo": tipo},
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

            codigo = _rodar_processo(cmd, pasta)
            salvos = _sincronizar_influenciadoras(client, org_id, pasta) if org_id else 0
            if codigo == 0:
                resumo = f"{ok_msg} ({salvos} perfis sincronizados)." if salvos else ok_msg
                return ("concluida", resumo, {"modulo": modulo, "tipo": tipo, "salvos": salvos})
            return (
                "erro",
                "A operacao de influenciadoras foi pausada ou interrompida.",
                {"modulo": modulo, "tipo": tipo, "salvos": salvos},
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
    with httpx.Client(timeout=30.0) as client:
        while True:
            try:
                enviar_heartbeat(client, "online")
                resp = client.post(
                    f"{API_URL}/api/worker/proxima-tarefa",
                    params={"worker_id": WORKER_ID},
                    headers=headers(),
                )
                resp.raise_for_status()
                tarefa = (resp.json() or {}).get("tarefa")

                if tarefa:
                    enviar_heartbeat(client, "ocupado")
                    status_final, resumo, resultado = executar_tarefa(client, tarefa)
                    client.post(
                        f"{API_URL}/api/worker/tarefas/{tarefa['id']}/concluir",
                        json={
                            "status": status_final,
                            "progresso": 100 if status_final == "concluida" else 0,
                            "log_resumo": resumo,
                            "resultado": resultado,
                        },
                        headers=headers(),
                    )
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
