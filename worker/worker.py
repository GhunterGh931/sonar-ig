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
        if modulo == "rastreador":
            pasta = Path(DIR_RASTREADOR) if DIR_RASTREADOR else None
            if not pasta or not (pasta / "rastreador.py").exists():
                return (
                    "erro",
                    "Modulo de monitoramento indisponivel neste servidor.",
                    {},
                )
            cmd = [python_exec, "rastreador.py", "--agendado"]
            if tipo == "teste_5_perfis":
                cmd.extend(["--teste", "5"])
            codigo = _rodar_processo(cmd, pasta)
            if codigo == 0:
                return (
                    "concluida",
                    "Rodada de monitoramento concluida com sucesso.",
                    {"modulo": modulo, "tipo": tipo},
                )
            return (
                "erro",
                "A rodada de monitoramento foi interrompida antes do fim.",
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
            codigo = _rodar_processo(cmd, pasta)
            salvos = _sincronizar_influenciadoras(client, org_id, pasta) if org_id else 0
            if codigo == 0:
                resumo = (
                    f"Busca concluida com sucesso ({salvos} perfis sincronizados)."
                    if salvos
                    else "Operacao de influenciadoras concluida com sucesso."
                )
                return ("concluida", resumo, {"modulo": modulo, "tipo": tipo, "salvos": salvos})
            return (
                "erro",
                "A busca de influenciadoras foi pausada ou interrompida.",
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
