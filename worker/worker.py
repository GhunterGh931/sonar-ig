import csv
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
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
MAX_TIMEOUT_TAREFA_SEG = max(60, int(os.getenv("SONAR_TASK_TIMEOUT_SEG", str(6 * 3600))))

LOG_PRIVADO = Path.cwd() / "worker_interno.log"
USERNAME_IG_RE = re.compile(r"^[a-z0-9._]{2,60}$")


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
    if WORKER_ID.lower().startswith("config-"):
        return
    payload = {
        "worker_id": WORKER_ID,
        "org_id": ORG_ID,
        "nome_maquina": socket.gethostname(),
        "sistema_operacional": f"{platform.system()} {platform.release()}",
        "status": status_atual,
        "detalhes": {"versao_worker": "0.5.0"},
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
        if ul and ul not in ignorados and not ul.endswith(".com") and USERNAME_IG_RE.match(ul):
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
        if resp.is_success:
            return bool((resp.json() or {}).get("cancelar", False))
    except Exception:
        pass
    return False


def _rodar_processo(
    client: httpx.Client,
    args: list[str],
    cwd: Path,
    timeout_seg: int | None = MAX_TIMEOUT_TAREFA_SEG,
    tarefa_id: int | None = None,
) -> tuple[int, dict[str, Any]]:
    env = os.environ.copy()
    env["PAINEL_IG"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"

    parar_ping = threading.Event()
    perfis_vistos: list[str] = []
    eventos: list[str] = []
    estado = {"perfil_atual": "", "etapa": "Iniciando execucao...", "progresso": 8, "cancelado": False}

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
                    estado["cancelado"] = True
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
        "cancelado": estado["cancelado"],
    }
    return (-999 if estado["cancelado"] else codigo), resumo_final


def _numero_int(val: Any) -> int | None:
    return sync_bidirecional._numero_int(val)


def _limpar_user(val: str | None) -> str:
    return sync_bidirecional._limpar_user(val)


def _filtrar_itens_seguros(valores: list[str]) -> list[str]:
    """Remove qualquer argumento que comece com '-' para impedir flag injection (B2)."""
    saida = []
    for item in valores:
        s = item.strip()
        if not s or s.startswith("-"):
            continue
        u = _limpar_user(s)
        if u:
            saida.append(f"@{u}")
    return saida


def _sincronizar_influenciadoras(
    client: httpx.Client,
    org_id: str,
    pasta: Path,
    *,
    iniciado_apos: float,
) -> int:
    """
    Envia APENAS o CSV criado/modificado durante esta tarefa especifica (st_mtime >= iniciado_apos),
    evitando vazar CSV antigo de outra agencia/execucao na mesma pasta (A5).
    """
    rel_dir = pasta / "relatorios"
    itens_map: dict[str, dict[str, Any]] = {}

    if rel_dir.exists():
        csvs = [
            p
            for p in rel_dir.glob("influenciadoras-*.csv")
            if p.stat().st_mtime >= (iniciado_apos - 0.5)
        ]
        csvs.sort(key=lambda p: p.stat().st_mtime)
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

    if ORG_ID and org_id != ORG_ID:
        return ("erro", "Tarefa pertence a outra organizacao; recusada por isolamento.", {})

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
            elif tipo == "rodada_completa":
                cmd = [python_exec, "rastreador.py", "--agendado"]
                ok_msg = "Rodada completa de monitoramento concluida com sucesso."
            else:
                return ("erro", "Tipo de tarefa nao permitido.", {})

            codigo, detalhe_exec = _rodar_processo(
                client,
                cmd,
                pasta,
                timeout_seg=MAX_TIMEOUT_TAREFA_SEG,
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
                boas = _filtrar_itens_seguros(
                    str(parametros.get("boas") or "").replace(",", "\n").splitlines()
                )
                ruins = _filtrar_itens_seguros(
                    str(parametros.get("ruins") or "").replace(",", "\n").splitlines()
                )
                if boas:
                    cmd.extend(["--boa", *boas])
                if ruins:
                    cmd.extend(["--ruim", *ruins])
                obs = str(parametros.get("obs") or "").strip()
                if obs and not obs.startswith("-"):
                    cmd.extend(["--obs", obs[:500]])
                melhoria = str(parametros.get("melhoria") or "").strip()
                if melhoria and not melhoria.startswith("-"):
                    cmd.extend(["--melhoria", melhoria[:500]])
                ok_msg = "Referencias e regras ensinadas a IA com sucesso."
            elif tipo == "avaliar_candidatas":
                linhas = _filtrar_itens_seguros(str(parametros.get("lista") or "").splitlines())
                if not linhas:
                    return ("erro", "Nenhum @ valido informado na lista.", {})
                arq_cand = pasta / f"candidatas_{org_id}.txt"
                arq_cand.write_text("\n".join(linhas) + "\n", encoding="utf-8")
                cmd = [
                    python_exec,
                    "buscar_influenciadoras.py",
                    "--sem-pausa",
                    "--modo",
                    "hibrido",
                    "--por-hora",
                    "10",
                    "--candidatas",
                    arq_cand.name,
                ]
                if parametros.get("ignorar_horario"):
                    cmd.append("--ignorar-horario")
                ok_msg = "Avaliacao da lista de candidatas concluida."
            elif tipo == "busca_personalizada":
                modo = parametros.get("modo") if parametros.get("modo") in ("hibrido", "api", "navegador") else "hibrido"
                qtd = str(max(1, min(50, int(parametros.get("quantidade") or 10))))
                max_p = str(max(1, min(50, int(parametros.get("max_perfis") or 10))))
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
            elif tipo == "busca_hibrida":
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
            else:
                return ("erro", "Tipo de tarefa nao permitido.", {})

            inicio_exec = time.time()
            codigo, detalhe_exec = _rodar_processo(
                client,
                cmd,
                pasta,
                timeout_seg=MAX_TIMEOUT_TAREFA_SEG,
                tarefa_id=tarefa.get("id"),
            )
            if codigo == 0 and org_id:
                salvos = _sincronizar_influenciadoras(
                    client, org_id, pasta, iniciado_apos=inicio_exec
                )
                resumo = f"{ok_msg} ({salvos} perfis sincronizados)." if salvos else ok_msg
                return (
                    "concluida",
                    resumo,
                    {"modulo": modulo, "tipo": tipo, "salvos": salvos, **detalhe_exec},
                )
            return (
                "erro",
                "A operacao de influenciadoras foi pausada ou interrompida.",
                {"modulo": modulo, "tipo": tipo, "salvos": 0, **detalhe_exec},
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
    if not ORG_ID:
        _registrar_log_interno("SONAR_ORG_ID ausente no .env (obrigatorio para isolamento multi-agencia).")
        return

    _registrar_log_interno(f"Worker '{WORKER_ID}' iniciado em {API_URL} (org={ORG_ID})")
    ultimo_sync_bi = 0.0
    pasta_influ = Path(DIR_INFLUENCIADORAS) if DIR_INFLUENCIADORAS else None

    with httpx.Client(timeout=60.0) as client:
        while True:
            try:
                enviar_heartbeat(client, "online")

                if pasta_influ and (time.time() - ultimo_sync_bi >= 60):
                    ultimo_sync_bi = time.time()
                    sync_bidirecional.ciclo_sync_bidirecional(
                        client, API_URL, headers(), ORG_ID, pasta_influ, _registrar_log_interno
                    )

                resp = _post_com_retry(
                    client,
                    f"{API_URL}/api/worker/proxima-tarefa",
                    params={"worker_id": WORKER_ID, "org_id": ORG_ID},
                    tentativas=2,
                )
                tarefa = (resp.json() or {}).get("tarefa")

                if tarefa:
                    enviar_heartbeat(client, "ocupado")
                    status_final, resumo, resultado = executar_tarefa(client, tarefa)
                    if not resultado.get("cancelado"):
                        _post_com_retry(
                            client,
                            f"{API_URL}/api/worker/tarefas/{tarefa['id']}/concluir",
                            json_body={
                                "status": status_final,
                                "progresso": 100 if status_final == "concluida" else 0,
                                "log_resumo": resumo,
                                "resultado": resultado,
                                "worker_id": WORKER_ID,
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
