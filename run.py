#!/usr/bin/env python3
"""Eagle IOT Analyzer — roda o diagnóstico de todos os equipamentos em campo.

Uso:
    python run.py                       # fonte definida no config.yaml
    python run.py --fonte simulado      # base fictícia para testar
    python run.py --fonte api           # API do sistema Eagle (EAGLE_API_TOKEN no ambiente)
    FINDER_API_KEY=... python run.py --fonte finder   # API finder, frota em frota.csv
    python run.py --fonte base          # base temporária no Supabase (DATABASE_URL no ambiente)
    python run.py --saida output/
"""
from __future__ import annotations

import argparse
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from analyzer.report import consolidar, salvar
from analyzer.rules import analisar_veiculo
from analyzer.sources import ApiSource, FinderSource, SimulatedSource

AQUI = Path(__file__).parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=AQUI / "config.yaml")
    ap.add_argument("--fonte", choices=["simulado", "api", "finder", "base"])
    ap.add_argument("--saida", default=AQUI / "output")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    if args.fonte:
        cfg["fonte"]["tipo"] = args.fonte

    agora = datetime.now(timezone.utc).replace(microsecond=0)
    inicio = agora - timedelta(hours=cfg["fonte"]["janela_horas"])
    tipo = cfg["fonte"]["tipo"]
    if tipo == "base":
        from analyzer.db import DbSource, conectar
        fonte = DbSource(conectar())
    else:
        fonte = (SimulatedSource(cfg, agora) if tipo == "simulado"
                 else FinderSource(cfg, AQUI) if tipo == "finder" else ApiSource(cfg))

    t0 = time.time()
    clientes = fonte.clientes()
    veiculos, ocorrencias, pontos = [], {}, 0
    for i, v in enumerate(fonte.veiculos(), 1):
        pos = fonte.posicoes(v, inicio, agora)
        pontos += len(pos)
        ocorrencias[v.id] = analisar_veiculo(v, pos, agora, cfg)
        veiculos.append(v)
        if i % 500 == 0:
            print(f"  {i} equipamentos analisados...")

    dados = consolidar(clientes, veiculos, ocorrencias, cfg, agora.isoformat())
    meta = [
        {"label": "Fonte", "value": cfg["fonte"]["tipo"]},
        {"label": "Janela", "value": f"{inicio.isoformat()} a {agora.isoformat()}"},
        {"label": "Gerado por", "value": "Eagle IOT Analyzer (run.py)"},
    ]
    salvar(dados, Path(args.saida), meta)
    r = dados["resumo"][0]
    print(f"{len(veiculos)} equipamentos, {pontos} posições em {time.time()-t0:.0f}s | "
          f"{r['pct_saudavel']}% saudáveis | {r['equip_criticos']} críticos | "
          f"{r['ocorrencias']} ocorrências | saída em {args.saida}")


if __name__ == "__main__":
    main()
