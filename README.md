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

## Estrutura

```
config.yaml          limites das regras e configuração das fontes
run.py               executa a análise e grava output/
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
