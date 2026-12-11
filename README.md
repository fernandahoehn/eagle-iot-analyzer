# Eagle IOT Analyzer

Motor que analisa a saúde dos rastreadores e periféricos em campo e gera
os dados do dashboard: ocorrências por equipamento, cenários, quem resolve
e o índice de prioridade de cada cliente.

## Rodar

```bash
pip install -r requirements.txt
python run.py --fonte simulado                     # base fictícia (2.030 equipamentos, 14 clientes)
FINDER_API_KEY=... python run.py --fonte finder    # API finder (histórico por placa/dia), frota em frota.csv
python run.py --fonte api                          # API Eagle genérica; token em EAGLE_API_TOKEN
python -m pytest -q                                # testes das regras
```

Chaves e tokens ficam só em variáveis de ambiente (modelo em `.env.example`).
`frota.csv` com dados reais e a pasta `output/` não vão para o git.

## Colocar online (robô + base de 7 dias)

```
API finder ──(coletor.py, a cada 15–30 min)──▶ Supabase: iot_posicoes (7 dias)
                                               │
                        coletor.py analisar ◀──┘ ──▶ iot_analises / iot_resultados
                                                       │
                                  painel (conector Supabase) ◀── views vw_painel_*
pg_cron, todo dia 03:00 + fim de cada análise: apaga o que tem mais de 7 dias
```

1. **Base:** no Supabase, abra o SQL Editor e rode `supabase/001_base_temporaria.sql`
   (pode rodar de novo; cria tabelas, views do painel e a limpeza automática).
2. **Frota:** com `DATABASE_URL` no ambiente, `python coletor.py frota frota.csv`
   (mesmo formato do `frota_exemplo.csv`; rode de novo sempre que a frota mudar).
3. **Robô**, uma das duas opções:
   - **GitHub Actions** (sem servidor): cadastre os secrets `DATABASE_URL` e `FINDER_API_KEY`
     em Settings › Secrets and variables › Actions. O workflow `.github/workflows/coletor.yml`
     roda a cada 30 min e também pelo botão *Run workflow*. Atenção ao limite de minutos
     do plano do GitHub em repositório privado.
   - **Servidor próprio**: `deploy/eagle-coletor.service` (systemd) roda
     `python coletor.py servico --intervalo 15` sem parar.
4. **Conferir:** `select * from vw_robo_status;` mostra a última coleta, análise e erros.

Comandos do robô:

```bash
python coletor.py frota frota.csv   # cadastro da frota
python coletor.py coletar           # só busca posições novas
python coletor.py analisar          # só roda as regras sobre a base
python coletor.py tudo              # coletar + analisar + limpar
python run.py --fonte base          # análise da base gerando os arquivos em output/
```

Na primeira coleta de cada placa o robô busca a janela inteira de análise (24 h);
depois, só o que chegou desde o último registro gravado (com 2 h de folga para
pontos atrasados). Repetir uma coleta não duplica nada.

O que fica na base: posições de 7 dias; resumo de cada análise por 7 dias
(alimenta `vw_painel_historico`); o detalhe completo só das 3 últimas análises.

Views para o painel: `vw_painel_resumo`, `vw_painel_clientes`, `vw_painel_ocorrencias`,
`vw_painel_cenarios`, `vw_painel_responsaveis`, `vw_painel_equipamentos`,
`vw_painel_historico` e `vw_robo_status`.

## Estrutura

```
config.yaml          limites das regras e configuração das fontes
run.py               executa a análise e grava output/
coletor.py           robô: coleta a API, grava na base, analisa e limpa
analyzer/db.py       acesso à base temporária (Supabase/Postgres)
supabase/            esquema da base, views do painel e limpeza de 7 dias
.github/workflows/   agendamento do robô no GitHub Actions
deploy/              serviço systemd para rodar o robô num servidor
analyzer/models.py   entidades (cliente, veículo, equipamento, posição, ocorrência)
analyzer/sources.py  fontes: API finder, API Eagle genérica, simulador
analyzer/rules.py    regras de diagnóstico
analyzer/report.py   saúde, prioridade por cliente e arquivos de saída
tests/               testes das regras
dashboard/index.html cópia da página do dashboard (versão publicada no claude.ai)
frota_exemplo.csv    modelo do cadastro de frota
```

A saída vai para `output/`, em JSON (para o dashboard) e CSV com `;` (para Excel):

| Arquivo | Conteúdo |
|---|---|
| resumo | KPIs da base inteira |
| clientes | saúde, contagens, índice de prioridade, faixa P1/P2/P3 e pauta de conversa |
| ocorrencias | cada problema: placa, cenário, severidade, o que foi visto, ação, responsável, evidência |
| cenarios | totais por tipo de problema |
| responsaveis | totais por quem resolve (Engenharia remota, Campo, Cliente, Plataforma) |
| equipamentos | status e nota de saúde (0–100) de cada equipamento |

## Ligar na API Eagle

Em `config.yaml`, seção `api`: ajustar `base_url`, os caminhos em `endpoints`
e o mapeamento `campos_posicao` (nome do campo na API → nome interno).
O código espera, por posição: data GPS, data de recebimento no servidor,
lat/lon, velocidade, ignição, satélites, HDOP, sinal GSM, tensão externa,
tensão da bateria interna, odômetro e um dicionário de sensores.
A data de recebimento no servidor é obrigatória: sem ela não dá para detectar buffer.

## Regras (analyzer/rules.py)

| Código | Cenário | Severidade |
|---|---|---|
| SEM_POSICAO | Ativo sem posição (2/6/24 h), com causa provável | médio → crítico |
| TELEPORT | Saltos acima de 250 km/h implícitos | alto / crítico |
| POSICAO_ATUAL_ERRADA | Último pacote recebido mais velho que outro já recebido | crítico |
| BUFFER | Pontos atrasados (>30 min) ou fora de ordem | alto |
| PERDA_SINAL | Lacunas >15 min com ignição ligada | alto / crítico |
| VELOCIDADE_INVALIDA | Acima do limite físico do tipo de veículo | alto |
| VELOCIDADE_DIVERGENTE | Velocidade incoerente com o deslocamento | médio |
| SENSOR_MUDO / ERRO / CONGELADO / INTERMITENTE | Sensores | médio / alto |
| CORTE_ENERGIA, TENSAO_FORA, BATERIA_INTERNA | Energia | médio / alto |
| GPS_RUIM, GPS_CONGELADO, GSM_FRACO | GPS e GSM | médio / alto |
| IGNICAO_OFF_MOVIMENTO, IGNICAO_CONSTANTE, ODOMETRO | Ignição e odômetro | médio / alto |

Para criar uma regra: escreva a função em `rules.py` (recebe veículo,
posições, agora, config; devolve lista de `Ocorrencia`), adicione em
`REGRAS` e um teste em `tests/test_rules.py`. Limites vão no `config.yaml`.

## Índice de prioridade do cliente

`(50% impacto + 30% gravidade + 20% volume) × peso do nível`
- impacto: % da frota ativa com caso crítico ou alto
- gravidade: penalidade média por equipamento (crítico 40, alto 15, médio 5, limitada a 100)
- volume: 50 × log10(equipamentos graves + 1), até 100
- peso: estratégico 1,0 · padrão 0,7 · básico 0,5
- P1 ≥ 25 · P2 ≥ 12 · P3 abaixo
