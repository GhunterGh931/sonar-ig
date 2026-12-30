-- =============================================================================
-- Sonar IG: Migracao 003 - Auditoria Completa de IPs, Acessos e Tentativas
-- Execute no SQL Editor do seu projeto Supabase.
-- =============================================================================

create table if not exists public.seguranca_logs_acesso (
  id bigint generated always as identity primary key,
  criado_em timestamptz not null default now(),
  evento text not null,
  sucesso boolean not null default false,
  status_http integer not null,
  ip text not null,
  pais text,
  email_tentado text,
  user_id uuid references auth.users(id) on delete set null,
  metodo text not null,
  rota text not null,
  user_agent text,
  origem text,
  motivo text,
  detalhes jsonb not null default '{}'::jsonb
);

create index if not exists seguranca_logs_criado_idx
  on public.seguranca_logs_acesso (criado_em desc);

create index if not exists seguranca_logs_ip_idx
  on public.seguranca_logs_acesso (ip, criado_em desc);

create index if not exists seguranca_logs_falhas_idx
  on public.seguranca_logs_acesso (criado_em desc)
  where sucesso = false;

alter table public.seguranca_logs_acesso enable row level security;

revoke all on table public.seguranca_logs_acesso from public, anon, authenticated;
revoke all on all sequences in schema public from public, anon, authenticated;

notify pgrst, 'reload schema';
