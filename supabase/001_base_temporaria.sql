-- Eagle IOT Analyzer — base temporária no Supabase (guarda só 7 dias)
-- Rodar inteiro no SQL Editor do projeto Supabase. Pode rodar de novo sem perder dados.
--
-- Fluxo:  API finder --(coletor.py coletar)--> iot_posicoes
--         iot_posicoes + iot_frota --(coletor.py analisar)--> iot_analises / iot_resultados
--         painel lê as views vw_painel_*  (sempre a última análise concluída)
--         pg_cron apaga tudo com mais de 7 dias, todo dia às 03:00 de Brasília
--         (o coletor chama a mesma limpeza ao fim de cada análise)

-- 1) Cadastro da frota (substitui o frota.csv; carregar com: python coletor.py frota frota.csv)
create table if not exists iot_frota (
  placa          text primary key,
  cliente_id     text not null,
  cliente        text not null,
  nivel          text not null default 'padrao',     -- estrategico | padrao | basico
  cidade         text default '',
  tipo           text not null default 'caminhao',   -- caminhao | carro | moto | empilhadeira
  ativo          boolean not null default true,
  modelo         text default '',
  firmware       text default '',
  tensao         smallint not null default 12,       -- 12 ou 24 V
  sensores       text default '',                    -- ex.: temp1:temperatura,temp2:temperatura
  imei           text,
  atualizado_em  timestamptz not null default now()
);

-- 2) Posições coletadas da API finder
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
  coletado_em      timestamptz not null default now()
);
-- recoletar o mesmo dia não duplica (server_time vazio também conta como igual)
create unique index if not exists iot_posicoes_unico
  on iot_posicoes (placa, gps_time, server_time) nulls not distinct;
create index if not exists iot_posicoes_placa_gps on iot_posicoes (placa, gps_time desc);
create index if not exists iot_posicoes_gps on iot_posicoes (gps_time);

-- 3) Registro de cada execução (coleta, análise, limpeza), para saber se o robô está vivo
create table if not exists iot_coletas (
  id           bigserial primary key,
  etapa        text not null default 'coleta',   -- coleta | analise | limpeza
  inicio       timestamptz not null default now(),
  fim          timestamptz,
  data_ref     date,
  registros    integer,
  placas       integer,
  erros        integer,
  status       text,          -- rodando | ok | parcial | erro
  mensagem     text
);
alter table iot_coletas add column if not exists etapa text not null default 'coleta';
alter table iot_coletas add column if not exists erros integer;
create index if not exists iot_coletas_inicio on iot_coletas (inicio desc);

-- 4) Resultado de cada análise: uma linha por execução + as tabelas do painel em jsonb
create table if not exists iot_analises (
  id           bigserial primary key,
  gerado_em    timestamptz not null default now(),
  janela_ini   timestamptz,
  janela_fim   timestamptz,
  fonte        text,
  status       text not null default 'rodando',   -- rodando | ok | erro
  resumo       jsonb
);
create index if not exists iot_analises_gerado on iot_analises (gerado_em desc);

create table if not exists iot_resultados (
  analise_id   bigint not null references iot_analises(id) on delete cascade,
  tabela       text   not null,   -- resumo | clientes | ocorrencias | cenarios | responsaveis | equipamentos
  linha        jsonb  not null
);
create index if not exists iot_resultados_analise on iot_resultados (analise_id, tabela);

-- a tabela de ocorrências do rascunho anterior foi substituída por iot_resultados
drop table if exists iot_ocorrencias;

-- 5) Views do painel: sempre a última análise concluída
create or replace view vw_ultima_analise as
  select * from iot_analises where status = 'ok' order by gerado_em desc limit 1;

create or replace view vw_painel_resumo as
  select r.* from iot_resultados x join vw_ultima_analise a on a.id = x.analise_id,
    jsonb_to_record(x.linha) as r(gerado_em timestamptz, janela_horas int, fonte text, clientes int,
      equipamentos int, ativos int, saudaveis int, pct_saudavel numeric, equip_criticos int,
      equip_altos int, ocorrencias int, clientes_p1 int)
  where x.tabela = 'resumo';

create or replace view vw_painel_clientes as
  select r.* from iot_resultados x join vw_ultima_analise a on a.id = x.analise_id,
    jsonb_to_record(x.linha) as r("rank" int, faixa text, cliente_id text, cliente text, nivel text,
      cidade text, frota int, ativos int, saudaveis int, pct_saudavel numeric, equip_graves int,
      equip_afetados int, criticos int, altos int, medios int, baixos int, principal_cenario text,
      impacto numeric, gravidade numeric, volume numeric, prioridade numeric, acoes_campo int,
      acoes_remotas int, acoes_cliente int, acoes_plataforma int, pauta_cliente text)
  where x.tabela = 'clientes';

create or replace view vw_painel_ocorrencias as
  select r.* from iot_resultados x join vw_ultima_analise a on a.id = x.analise_id,
    jsonb_to_record(x.linha) as r(id text, cliente_id text, cliente text, placa text, veiculo_id text,
      equipamento_id text, modelo text, regra text, cenario text, severidade text,
      severidade_nome text, sev_ordem int, detalhe text, acao text, responsavel text, evidencia text)
  where x.tabela = 'ocorrencias';

create or replace view vw_painel_cenarios as
  select r.* from iot_resultados x join vw_ultima_analise a on a.id = x.analise_id,
    jsonb_to_record(x.linha) as r(cenario text, regra text, ocorrencias int, equipamentos int,
      clientes int, criticos int, altos int, medios int, responsavel text)
  where x.tabela = 'cenarios';

create or replace view vw_painel_responsaveis as
  select r.* from iot_resultados x join vw_ultima_analise a on a.id = x.analise_id,
    jsonb_to_record(x.linha) as r(responsavel text, ocorrencias int, criticos int)
  where x.tabela = 'responsaveis';

create or replace view vw_painel_equipamentos as
  select r.* from iot_resultados x join vw_ultima_analise a on a.id = x.analise_id,
    jsonb_to_record(x.linha) as r(cliente_id text, cliente text, veiculo_id text, placa text, tipo text,
      ativo boolean, equipamento text, modelo text, firmware text, saude int, status text,
      ocorrencias int, cenarios text)
  where x.tabela = 'equipamentos';

-- tendência dos últimos 7 dias: um ponto por análise
create or replace view vw_painel_historico as
  select a.gerado_em,
         (a.resumo->>'pct_saudavel')::numeric  as pct_saudavel,
         (a.resumo->>'equip_criticos')::int    as equip_criticos,
         (a.resumo->>'equip_altos')::int       as equip_altos,
         (a.resumo->>'ocorrencias')::int       as ocorrencias,
         (a.resumo->>'clientes_p1')::int       as clientes_p1
  from iot_analises a where a.status = 'ok' order by a.gerado_em;

-- saúde do próprio robô: última execução de cada etapa
create or replace view vw_robo_status as
  select distinct on (etapa) etapa, inicio, fim, status, registros, placas, erros, mensagem
  from iot_coletas order by etapa, inicio desc;

-- 6) Ninguém de fora lê essas tabelas: só a service_role / postgres (coletor e painel via conector)
alter table iot_frota      enable row level security;
alter table iot_posicoes   enable row level security;
alter table iot_coletas    enable row level security;
alter table iot_analises   enable row level security;
alter table iot_resultados enable row level security;
-- as views rodam com os direitos de quem consulta, então também ficam fechadas
alter view vw_ultima_analise      set (security_invoker = on);
alter view vw_painel_resumo       set (security_invoker = on);
alter view vw_painel_clientes     set (security_invoker = on);
alter view vw_painel_ocorrencias  set (security_invoker = on);
alter view vw_painel_cenarios     set (security_invoker = on);
alter view vw_painel_responsaveis set (security_invoker = on);
alter view vw_painel_equipamentos set (security_invoker = on);
alter view vw_painel_historico    set (security_invoker = on);
alter view vw_robo_status         set (security_invoker = on);

-- 7) Limpeza automática: todo dia às 03:00 (horário de Brasília = 06:00 UTC)
--    (o coletor também limpa ao fim de cada análise, então nada passa de 7 dias
--     mesmo se o pg_cron estiver desligado)
create or replace function iot_limpar_7_dias() returns void language sql as $$
  delete from iot_posicoes where gps_time    < now() - interval '7 days';
  delete from iot_analises where gerado_em   < now() - interval '7 days';  -- resultados vão junto (cascade)
  delete from iot_coletas  where inicio      < now() - interval '7 days';
  -- detalhe completo (ocorrências, equipamentos...) só das 3 últimas análises;
  -- das demais fica o resumo em iot_analises, que alimenta o histórico de 7 dias
  delete from iot_resultados where analise_id not in
    (select id from iot_analises order by gerado_em desc limit 3);
$$;

create extension if not exists pg_cron;
select cron.schedule('iot-limpeza-7-dias', '0 6 * * *', 'select iot_limpar_7_dias()');
