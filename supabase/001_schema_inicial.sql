-- =============================================================================
-- Sonar IG: Schema Multi-Tenant Inicial (Supabase / Postgres)
-- Modulos: Rastreador IG + Influenciadoras + Fila de Tarefas para Workers
-- Execute no SQL Editor do seu projeto Supabase.
-- =============================================================================

-- 1. Schema privado para funcoes auxiliares de RLS (nao exposto na API publica)
create schema if not exists private;
grant usage on schema private to authenticated;

-- 2. Organizacoes (clientes/workspaces, incluindo sua agencia interna)
create table if not exists public.organizacoes (
  id uuid primary key default gen_random_uuid(),
  nome text not null,
  slug text not null unique,
  plano text not null default 'interno' check (plano in ('interno', 'starter', 'pro', 'agencia')),
  modulos_ativos text[] not null default array['rastreador', 'influenciadoras'],
  limite_perfis integer not null default 300 check (limite_perfis >= 0),
  limite_buscas_dia integer not null default 50 check (limite_buscas_dia >= 0),
  ativo boolean not null default true,
  criado_em timestamptz not null default now()
);

-- 3. Membros de cada organizacao (liga auth.users a organizacoes)
create table if not exists public.membros_organizacao (
  id bigint generated always as identity primary key,
  org_id uuid not null references public.organizacoes(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  papel text not null default 'membro' check (papel in ('dono', 'admin', 'membro')),
  criado_em timestamptz not null default now(),
  unique (org_id, user_id)
);

create index if not exists membros_org_user_idx on public.membros_organizacao (user_id, org_id);
create index if not exists membros_org_org_idx on public.membros_organizacao (org_id);

-- Funcao auxiliar otimizada para RLS (evita recursao e usa indice)
create or replace function private.pertence_organizacao(target_org_id uuid)
returns boolean
language sql
security definer
set search_path = ''
as $$
  select exists (
    select 1
    from public.membros_organizacao
    where org_id = target_org_id
      and user_id = (select auth.uid())
  );
$$;

revoke execute on function private.pertence_organizacao(uuid) from public, anon;
grant execute on function private.pertence_organizacao(uuid) to authenticated;

-- 4. Modulo Rastreador IG: perfis monitorados
create table if not exists public.perfis_monitorados (
  id bigint generated always as identity primary key,
  org_id uuid not null references public.organizacoes(id) on delete cascade,
  username text not null,
  nome_marca text,
  tipo text not null default 'marca' check (tipo in ('marca', 'dono', 'concorrente')),
  monitorar boolean not null default true,
  falhas_consecutivas integer not null default 0,
  ultima_verificacao timestamptz,
  criado_em timestamptz not null default now(),
  unique (org_id, username)
);

create index if not exists perfis_monitorados_org_idx on public.perfis_monitorados (org_id);

-- 5. Modulo Rastreador IG: posts detectados
create table if not exists public.posts_detectados (
  id bigint generated always as identity primary key,
  org_id uuid not null references public.organizacoes(id) on delete cascade,
  perfil_id bigint references public.perfis_monitorados(id) on delete set null,
  ig_post_id text not null,
  permalink text,
  legenda text,
  texto_ocr text,
  categoria text default 'depoimento' check (categoria in ('resultado', 'depoimento', 'evento', 'outro')),
  status text not null default 'pendente' check (status in ('pendente', 'aprovado', 'descartado', 'publicado')),
  dados_extra jsonb not null default '{}'::jsonb,
  detectado_em timestamptz not null default now(),
  unique (org_id, ig_post_id)
);

create index if not exists posts_detectados_org_status_idx on public.posts_detectados (org_id, status);
create index if not exists posts_detectados_perfil_idx on public.posts_detectados (perfil_id);

-- 6. Modulo Influenciadoras: candidatas avaliadas
create table if not exists public.influenciadoras (
  id bigint generated always as identity primary key,
  org_id uuid not null references public.organizacoes(id) on delete cascade,
  username text not null,
  nome text,
  seguidores integer,
  mediana_views integer,
  nota_ia integer check (nota_ia between 0 and 100),
  justificativa_ia text,
  convite_sugerido text,
  status text not null default 'sugerida' check (status in ('sugerida', 'aprovada', 'descartada', 'convidada', 'visitou')),
  motivo_descarte text,
  origem text default 'hibrido',
  dados_extra jsonb not null default '{}'::jsonb,
  criado_em timestamptz not null default now(),
  atualizado_em timestamptz not null default now(),
  unique (org_id, username)
);

create index if not exists influenciadoras_org_status_idx on public.influenciadoras (org_id, status);

-- 7. Fila de tarefas para Workers (coleta IG, geracao de arte, sincronizacao)
create table if not exists public.fila_tarefas (
  id bigint generated always as identity primary key,
  org_id uuid not null references public.organizacoes(id) on delete cascade,
  criado_por uuid references auth.users(id) on delete set null,
  modulo text not null check (modulo in ('rastreador', 'influenciadoras')),
  tipo_tarefa text not null,
  parametros jsonb not null default '{}'::jsonb,
  status text not null default 'pendente' check (status in ('pendente', 'em_execucao', 'concluida', 'erro', 'cancelada')),
  worker_id text,
  progresso integer not null default 0 check (progresso between 0 and 100),
  log_resumo text,
  resultado jsonb not null default '{}'::jsonb,
  criado_em timestamptz not null default now(),
  iniciado_em timestamptz,
  finalizado_em timestamptz
);

create index if not exists fila_tarefas_org_status_idx on public.fila_tarefas (org_id, status, criado_em desc);
create index if not exists fila_tarefas_pendentes_idx on public.fila_tarefas (criado_em asc) where status = 'pendente';

-- 8. Workers registrados (monitoramento de saude no painel)
create table if not exists public.workers_status (
  worker_id text primary key,
  org_id uuid references public.organizacoes(id) on delete cascade,
  nome_maquina text not null,
  sistema_operacional text,
  status text not null default 'online' check (status in ('online', 'ocupado', 'pausado', 'offline')),
  ultimo_ping timestamptz not null default now(),
  detalhes jsonb not null default '{}'::jsonb
);

create index if not exists workers_status_org_idx on public.workers_status (org_id);

-- =============================================================================
-- ROW LEVEL SECURITY (RLS) EM TODAS AS TABELAS
-- =============================================================================

alter table public.organizacoes enable row level security;
alter table public.membros_organizacao enable row level security;
alter table public.perfis_monitorados enable row level security;
alter table public.posts_detectados enable row level security;
alter table public.influenciadoras enable row level security;
alter table public.fila_tarefas enable row level security;
alter table public.workers_status enable row level security;

-- Organizacoes: usuario ve apenas as organizacoes das quais e membro
drop policy if exists "org_select_membro" on public.organizacoes;
create policy "org_select_membro" on public.organizacoes
  for select to authenticated
  using ((select private.pertence_organizacao(id)));

-- Membros: usuario ve apenas seus proprios vinculos
drop policy if exists "membros_select_proprio" on public.membros_organizacao;
create policy "membros_select_proprio" on public.membros_organizacao
  for select to authenticated
  using (user_id = (select auth.uid()));

-- Perfis monitorados
drop policy if exists "perfis_all_membro" on public.perfis_monitorados;
create policy "perfis_all_membro" on public.perfis_monitorados
  for all to authenticated
  using ((select private.pertence_organizacao(org_id)))
  with check ((select private.pertence_organizacao(org_id)));

-- Posts detectados
drop policy if exists "posts_all_membro" on public.posts_detectados;
create policy "posts_all_membro" on public.posts_detectados
  for all to authenticated
  using ((select private.pertence_organizacao(org_id)))
  with check ((select private.pertence_organizacao(org_id)));

-- Influenciadoras
drop policy if exists "influenciadoras_all_membro" on public.influenciadoras;
create policy "influenciadoras_all_membro" on public.influenciadoras
  for all to authenticated
  using ((select private.pertence_organizacao(org_id)))
  with check ((select private.pertence_organizacao(org_id)));

-- Fila de tarefas
drop policy if exists "tarefas_all_membro" on public.fila_tarefas;
create policy "tarefas_all_membro" on public.fila_tarefas
  for all to authenticated
  using ((select private.pertence_organizacao(org_id)))
  with check ((select private.pertence_organizacao(org_id)));

-- Workers status
drop policy if exists "workers_select_membro" on public.workers_status;
create policy "workers_select_membro" on public.workers_status
  for select to authenticated
  using ((select private.pertence_organizacao(org_id)));
