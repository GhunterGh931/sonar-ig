# Sonar IG

Plataforma web unificada (tema escuro) que reune os modulos **Rastreador IG** e **Influenciadoras** em uma arquitetura SaaS pronta para uso interno e futura comercializacao para clientes pagantes em todas as plataformas (Windows, macOS, Linux e celular).

## Arquitetura de protecao de codigo

Para proteger o codigo fonte e manter seu computador leve, o sistema e dividido em 4 partes:

1. **Painel Web (`web/`):** interface responsiva em tema escuro. Fica hospedada na web (Vercel ou Cloudflare Pages) e nao contem nenhuma chave de API nem regra secreta.
2. **Banco e Autenticacao (`supabase/`):** Postgres no Supabase com isolamento multi-tenant via **Row Level Security (RLS)**. Cada organizacao tem seu plano e lista de `modulos_ativos` (`rastreador`, `influenciadoras` ou ambos).
3. **Backend na Nuvem (`backend/`):** API em FastAPI onde ficam as chaves `.env`, prompts de IA, integracoes (Gemini, Meta Graph API, Trello, Google Sheets) e regras de negocio. Este codigo nunca sai do seu servidor.
4. **Worker de Coleta (`worker/`):** executavel leve que puxa tarefas da fila na API e devolve os resultados. Nao possui chaves de IA nem do banco. Pode ser compilado para codigo de maquina nativo com **Nuitka** (`.exe` no Windows, binario nativo no macOS/Linux) sem deixar arquivos `.py` legiveis.

## Estrutura de pastas

```text
sonar-ig/
├── README.md
├── supabase/
│   └── 001_schema_inicial.sql   # Tabelas multi-tenant, indices e RLS
├── backend/                     # API FastAPI (roda na nuvem)
│   ├── .env.exemplo
│   ├── requirements.txt
│   └── app/
│       ├── config.py
│       ├── auth.py
│       └── main.py
├── web/                         # Painel Web unificado (tema escuro)
│   ├── config.exemplo.js
│   ├── index.html
│   ├── styles.css
│   └── app.js
└── worker/                      # Worker de coleta (compilavel com Nuitka)
    ├── .env.exemplo
    ├── requirements.txt
    ├── worker.py
    └── build_nuitka.ps1
```

## Como configurar (Fase 1)

### 1. Banco de dados (Supabase)
1. Abra o **SQL Editor** no seu projeto Supabase.
2. Em projeto novo, execute `supabase/001_schema_inicial.sql`. Em projeto ja existente, execute `supabase/002_hardening_seguranca.sql` e `supabase/003_logs_acesso_auditoria.sql` para criar as tabelas exclusivas de 2FA/sessoes cifradas (`seguranca_2fa` e `seguranca_sessoes`), a tabela de auditoria de IPs e dispositivos (`seguranca_logs_acesso`) e fechar o acesso direto PostgREST para `anon` e `authenticated`.
3. Crie sua organizacao inicial e vincule seu usuario na tabela `membros_organizacao`.

### 2. Backend (API na nuvem ou teste local)
```powershell
cd backend
# Abra o arquivo .env (ja criado e ignorado pelo Git) e cole a Secret Key
# do painel API Keys do Supabase em SUPABASE_SERVICE_ROLE_KEY=
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### 3. Painel Web (Login Supabase Auth + Realtime)
```powershell
cd web
# O arquivo config.js ja esta configurado com URL e Publishable Key publicas.
python -m http.server 5500
```
Acesse `http://127.0.0.1:5500` no navegador, crie sua conta ou faca login e clique em **Criar organizacao** no primeiro acesso.

### 4. Worker de Coleta
```powershell
cd worker
# O arquivo .env ja esta sincronizado com o WORKER_SHARED_SECRET do backend.
pip install -r requirements.txt
python worker.py
```

## Importacao das bases locais para o Supabase

Para sincronizar os perfis existentes do Rastreador IG (`perfis.csv`) e das Influenciadoras (`base_influenciadoras_referencia.csv`, `influenciadoras_ja_chamadas.csv`, `influenciadoras_sugeridas.json` e relatorios CSV) com o Supabase sem duplicar registros:

```powershell
python supabase/importar_dados_locais.py
```

## Automacao sem abrir terminal (Windows)

Voce nao precisa abrir nenhum terminal manualmente:

- **`Instalar-Automatico-Windows.bat` (rodar 1 vez):** cria um atalho na pasta Inicializar do Windows (sem precisar de Administrador) para iniciar Backend, Painel Web e Worker **invisiveis em segundo plano** sempre que o PC ligar, gravando logs em `logs/`.
- **`Abrir-Sonar-IG.bat`:** garante que os servicos estejam rodando em segundo plano e abre o painel direto no navegador.
- **`Parar-Sonar-IG.bat`:** encerra os servicos em segundo plano com 1 clique.

Quando o Backend e o Painel Web forem publicados na nuvem, o servico local passa a rodar apenas o **Worker** (e ja detecta automaticamente o executavel compilado `worker\dist\SonarIG-Worker.exe` se existir).

## Controle de acesso (Gerente Geral / Super Admin)

- O cadastro publico na tela de login e desativado (apenas usuarios liberados entram).
- Os e-mails listados em `SUPER_ADMIN_EMAILS` no backend entram como **Gerente Geral**, com:
  - Seletor no menu lateral para alternar entre **Todas as agencias (todos os leads, perfis e tarefas juntos)** ou filtrar uma agencia especifica.
  - Aba exclusiva **Administracao** para criar novas agencias/clientes (plano e modulos), adicionar usuarios ja vinculados a cada agencia (`membro`, `admin` ou `dono`) e bloquear ou reativar acessos com 1 clique.

- **Seguranca reforçada (sem Supabase exposto no HTML + 2FA obrigatorio + bloqueio brute force):**
  - O frontend (`web/`) e a extensao Chrome nao possuem mais URL nem chave do Supabase; toda autenticacao e operacao passa exclusivamente pelo Backend FastAPI.
  - **Autenticacao de Dois Fatores (2FA / TOTP) obrigatoria** para todos os usuarios (Google Authenticator, Authy ou Microsoft Authenticator), com QR Code automatico no primeiro login e opcao **Resetar 2FA** na aba Administracao.
  - **Protecao contra Brute Force:** apos 3 tentativas erradas de senha ou codigo 2FA, o IP e o usuario ficam bloqueados por **5 minutos (300 segundos)** com resposta HTTP 429.
- **Acesso rapido a Influenciadoras Chamadas:** botao dedicado no menu lateral, na Visao Geral e na aba Influenciadoras para listar todas as influenciadoras ja chamadas (`convidada` + `visitou`).
- **Clientes do Verificador de Perfis (Carrosseis) com lista editavel:** atalho direto para a lista de clientes/perfis monitorados com filtro por tipo (`marca`, `dono`, `concorrente`), botao 1-clique para abrir o IG ou copiar `@`, e edicao/remocao direta no painel.
- **Exportacao personalizada de relatorios:** modal para escolher formato (CSV/Excel ou Markdown), grupos/status, nota IA minima, colunas e perfis individuais.
- **Envio de Convites Assistido (meta 50/dia):** fila das influenciadoras aprovadas com gerador automatico de variacoes de mensagem (variando saudacao, primeiro nome, elogio, proposta e fechamento), contador diario (0/50) e botao 1-clique para copiar a mensagem, abrir o chat DM (`ig.me/m/@perfil`) e marcar automaticamente como `convidada`.
- **Sincronizacao bidirecional continua (a cada 60 segundos):** o Worker mantem uma conversa automatica constante entre os arquivos Excel/CSV locais, a Planilha Google oficial e o site na nuvem. O que voce roda offline sobe sozinho para o site, e tudo que voce ou a Social Media clica em **Aprovar**, **Convite + Convidar** ou **Reprovar** no site/extensao atualiza automaticamente os `.xlsx`/`.csv` locais e a Planilha Google (sem nunca sobrescrever decisoes humanas ja salvas).
- **Extensao Chrome/Edge (`extensao-chrome/`):** barra flutuante em tema escuro direto dentro do `instagram.com` com **Aprovar**, **Convite + DM**, **Reprovar (com motivo)** e **avanco automatico para o proximo perfil sugerido da fila**. Para instalar: abra `chrome://extensions` (ou `edge://extensions`), ative **Modo do desenvolvedor** e clique em **Carregar sem compactacao** apontando para a pasta `extensao-chrome/`.

## Deploy 100% online na nuvem

1. **Backend (`backend/`):** suba este repositorio no GitHub (privado) e conecte no **Render** usando o arquivo `render.yaml` (ou `backend/Dockerfile` em qualquer VPS/Railway). Preencha `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `WORKER_SHARED_SECRET` e `CORS_ORIGINS` nas variaveis de ambiente do servidor.
2. **Painel Web (`web/`):** publique a pasta `web/` na **Vercel** ou **Cloudflare Pages** (ja inclui `web/vercel.json` com cabecalhos de seguranca). Aponte `API_URL` em `web/config.js` para a URL do seu Backend na nuvem.
3. **Worker de Coleta (`worker/`):** aponte `SONAR_API_URL` no `worker/.env` para a URL do Backend na nuvem e compile com `build_nuitka.ps1` para distribuir sem expor codigo fonte.

## Compilacao protegida do Worker (Nuitka)

Para distribuir o Worker em outro computador Windows sem expor o codigo Python:

```powershell
cd worker
pip install nuitka ordered-set zstandard
.\build_nuitka.ps1
```

O binario nativo sera gerado em `worker\dist\SonarIG-Worker.exe`. Para gerar versoes de **Windows, macOS e Linux** automaticamente, o workflow ja esta pronto em `.github/workflows/build-worker.yml` (basta dar `git push` no GitHub ou acionar manualmente na aba Actions).

## Proximas fases

- **Fase 2:** tela de login real com Supabase Auth no `web/`, listagem/aprovacao de posts do Rastreador IG e avaliacao visual de Influenciadoras direto no navegador.
- **Fase 3:** conectar os scripts reais de coleta (`rastreador.py` e `buscar_influenciadoras.py`) dentro do `worker/worker.py`.
- **Fase 4:** limites por plano, painel administrativo de clientes e integracao de pagamento (Stripe ou Asaas).
