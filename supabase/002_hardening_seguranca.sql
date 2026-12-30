-- =============================================================================
-- Sonar IG: Migracao 002 - Hardening de Seguranca, 2FA no Servidor e Isolamento
-- Execute no SQL Editor do seu projeto Supabase.
-- =============================================================================

-- 1. Colunas por organizacao para configuracao de convite e planilha isolada (A6, M10)
alter table public.organizacoes
  add column if not exists config_convite jsonb not null default '{}'::jsonb,
  add column if not exists gsheet_webapp_url text,
  add column if not exists gsheet_webapp_key_enc text;

-- Remove registros antigos de config misturados em workers_status
delete from public.workers_status where worker_id like 'config-convite-%';

-- 2. Constraints de validacao de username no banco (A3)
do $$
begin
  if not exists (
    select 1 from pg_constraint where conname = 'perfis_monitorados_username_chk'
  ) then
    alter table public.perfis_monitorados
      add constraint perfis_monitorados_username_chk
      check (username ~ '^[a-z0-9._]{2,60}$') not valid;
  end if;

  if not exists (
    select 1 from pg_constraint where conname = 'influenciadoras_username_chk'
  ) then
    alter table public.influenciadoras
      add constraint influenciadoras_username_chk
      check (username ~ '^[a-z0-9._]{2,60}$') not valid;
  end if;
end $$;

-- 3. Tabelas exclusivas de seguranca do servidor (C1, A1, M3, M4, M5, M6)
-- Acessiveis APENAS pelo backend via service_role (zero acesso anon/authenticated).
create table if not exists public.seguranca_2fa (
  user_id uuid primary key references auth.users(id) on delete cascade,
  totp_secret_enc text,
  totp_enabled boolean not null default false,
  ultimo_passo_totp bigint not null default 0,
  sessao_versao integer not null default 1,
  atualizado_em timestamptz not null default now()
);

create table if not exists public.seguranca_sessoes (
  jti text primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  tipo text not null check (tipo in ('pre_auth', 'session')),
  sessao_versao integer not null default 1,
  totp_pending_enc text,
  revogado boolean not null default false,
  expira_em timestamptz not null,
  criado_em timestamptz not null default now()
);

create index if not exists seguranca_sessoes_user_idx
  on public.seguranca_sessoes (user_id, tipo);

create index if not exists seguranca_sessoes_expira_idx
  on public.seguranca_sessoes (expira_em);

alter table public.seguranca_2fa enable row level security;
alter table public.seguranca_sessoes enable row level security;

-- 4. Fechar 100% do acesso direto PostgREST para anon e authenticated (A2)
-- Toda leitura e escrita passa obrigatoriamente pela API FastAPI com 2FA.
drop policy if exists "org_select_membro" on public.organizacoes;
drop policy if exists "membros_select_proprio" on public.membros_organizacao;
drop policy if exists "perfis_all_membro" on public.perfis_monitorados;
drop policy if exists "posts_all_membro" on public.posts_detectados;
drop policy if exists "influenciadoras_all_membro" on public.influenciadoras;
drop policy if exists "tarefas_all_membro" on public.fila_tarefas;
drop policy if exists "workers_select_membro" on public.workers_status;

revoke all on all tables in schema public from public, anon, authenticated;
revoke all on all sequences in schema public from public, anon, authenticated;
revoke all on all routines in schema public from public, anon, authenticated;
revoke usage on schema private from public, anon, authenticated;

alter default privileges in schema public
  revoke all on tables from public, anon, authenticated;
alter default privileges in schema public
  revoke all on sequences from public, anon, authenticated;
alter default privileges in schema public
  revoke all on routines from public, anon, authenticated;
