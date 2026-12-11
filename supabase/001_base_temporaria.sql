-- Eagle IOT Analyzer — base temporária de posições no Supabase
-- Rodar no SQL Editor do projeto Supabase.
-- RASCUNHO: os nomes de campo da API finder ainda serão confirmados com uma resposta real.

-- 1) Posições coletadas da API finder (guardadas por 7 dias)
create table if not exists iot_posicoes (
  id               bigserial primary key,
  placa            text        not null,
  gps_time         timestamptz not null,   -- quando o ponto aconteceu
  server_time      timestamptz,            -- quando a plataforma recebeu (essencial para detectar buffer)
  lat              double precision,
  lon              double precision,
  speed            real,
  ignition         boolean,
  satellites       smallint,
  hdop             real,
  gsm_signal       smallint,
  ext_voltage      real,
  battery_voltage  real,
  odometer         double precision,
  sensores         jsonb,                  -- temperaturas, combustível etc.
  bruto            jsonb,                  -- registro original da API, para auditoria
  coletado_em      timestamptz not null default now(),
  unique (placa, gps_time, server_time)    -- recoletar o mesmo período não duplica
);
create index if not exists iot_posicoes_placa_gps on iot_posicoes (placa, gps_time desc);
create index if not exists iot_posicoes_gps on iot_posicoes (gps_time);

-- 2) Registro de cada coleta (para saber se a coleta em si falhou)
create table if not exists iot_coletas (
  id           bigserial primary key,
  inicio       timestamptz not null default now(),
  fim          timestamptz,
  data_ref     date,
  registros    integer,
  placas       integer,
  status       text,          -- ok | erro
  mensagem     text
);

-- 3) Resultado da análise (ocorrências), também temporário
create table if not exists iot_ocorrencias (
  id            bigserial primary key,
  analisado_em  timestamptz not null default now(),
  placa         text not null,
  cliente_id    text,
  regra         text not null,
  cenario       text,
  severidade    text,
  detalhe       text,
  acao          text,
  responsavel   text,
  evidencia     jsonb
);
create index if not exists iot_ocorrencias_quando on iot_ocorrencias (analisado_em desc);

-- 4) Ninguém de fora lê essas tabelas: só a service_role (motor e funções)
alter table iot_posicoes    enable row level security;
alter table iot_coletas     enable row level security;
alter table iot_ocorrencias enable row level security;

-- 5) Limpeza automática: todo dia às 03:00 (horário de Brasília = 06:00 UTC)
create extension if not exists pg_cron;
select cron.schedule(
  'iot-limpeza-7-dias',
  '0 6 * * *',
  $$
    delete from iot_posicoes    where gps_time     < now() - interval '7 days';
    delete from iot_ocorrencias where analisado_em < now() - interval '7 days';
    delete from iot_coletas     where inicio       < now() - interval '7 days';
  $$
);
