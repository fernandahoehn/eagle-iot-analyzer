#!/usr/bin/env python3
"""Eagle IOT Analyzer — robô que mantém a base temporária e o painel atualizados.

Variáveis de ambiente:
    DATABASE_URL     conexão Postgres do Supabase (obrigatória)
    FINDER_API_KEY   chave da API finder (para coletar)

Uso:
    python coletor.py frota frota.csv        # grava/atualiza o cadastro da frota na base
    python coletor.py coletar                # busca posições novas na API finder e grava
    python coletor.py analisar               # roda as regras sobre a base e grava o resultado do painel
    python coletor.py tudo                   # coletar + analisar (+ limpeza de 7 dias)
    python coletor.py servico --intervalo 15 # fica rodando: "tudo" a cada 15 minutos
"""
from __future__ import annotations

import argparse
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from analyzer import db
from analyzer.report import consolidar
from analyzer.rules import analisar_veiculo
from analyzer.sources import FinderSource

AQUI = Path(__file__).parent


def agora_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def log(msg: str):
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


# ------------------------------------------------------------------ coleta
def coletar(cfg: dict, conn, threads: int, guardar_bruto: bool) -> dict:
    """Para cada placa, pede à API os dias que cobrem o período ainda não coletado
    e grava só o que chegou depois do último registro gravado (o resto o banco ignora)."""
    agora = agora_utc()
    fonte = FinderSource(cfg, None)
    _, veiculos = db.ler_frota(conn)
    if not veiculos:
        raise SystemExit("A tabela iot_frota está vazia: rode  python coletor.py frota frota.csv")
    ultimo = db.ultimo_recebido(conn)
    janela = timedelta(hours=cfg["fonte"]["janela_horas"])
    folga = timedelta(hours=cfg.get("coleta", {}).get("folga_horas", 2))
    exec_id = db.abrir_execucao(conn, "coleta", agora.date())

    def tarefa(v):
        desde = ultimo.get(v.placa)
        # primeira vez: busca a janela de análise inteira; depois só desde o último recebido (com folga)
        ini = agora - janela if desde is None else max(agora - janela, desde - folga)
        itens = []
        for dia in fonte.dias(ini, agora):
            for bruto in fonte.buscar(v.placa, dia):
                p = fonte.normalizar(bruto, v)
                if p is None:
                    continue
                if desde is not None and p.server_time < desde:
                    continue   # já gravado numa coleta anterior
                itens.append((p, bruto if guardar_bruto else None))
        return v, itens

    gravados, erros, msgs = 0, 0, []
    t0 = time.time()
    try:
        with ThreadPoolExecutor(max_workers=threads) as ex:
            futuros = {ex.submit(tarefa, v) for v in veiculos}
            for i, f in enumerate(as_completed(futuros), 1):
                futuros.discard(f)   # libera a memória das posições já gravadas
                try:
                    v, itens = f.result()
                    gravados += db.gravar_posicoes(conn, v.placa, itens)
                except Exception as e:   # uma placa com erro não derruba a coleta
                    conn.rollback()
                    erros += 1
                    if len(msgs) < 5:
                        msgs.append(f"{type(e).__name__}: {e}"[:300])
                if i % 200 == 0:
                    log(f"  coleta: {i}/{len(veiculos)} placas, {gravados} posições novas")
    except BaseException as e:
        db.fechar_execucao(conn, exec_id, "erro", gravados, len(veiculos), erros, f"{type(e).__name__}: {e}")
        raise
    status = "ok" if erros == 0 else ("erro" if erros == len(veiculos) else "parcial")
    db.fechar_execucao(conn, exec_id, status, gravados, len(veiculos), erros, " | ".join(msgs))
    log(f"coleta {status}: {len(veiculos)} placas, {gravados} posições novas, {erros} placas com erro, "
        f"{time.time() - t0:.0f}s")
    if msgs:
        log("  primeiros erros: " + " | ".join(msgs))
    return {"status": status, "gravados": gravados, "erros": erros}


# ------------------------------------------------------------------ análise
def analisar(cfg: dict, conn) -> int:
    agora = agora_utc()
    inicio = agora - timedelta(hours=cfg["fonte"]["janela_horas"])
    exec_id = db.abrir_execucao(conn, "analise", agora.date())
    t0 = time.time()
    try:
        fonte = db.DbSource(conn)
        clientes = fonte.clientes()
        veiculos, ocorrencias, pontos = [], {}, 0
        for v in fonte.veiculos():
            pos = fonte.posicoes(v, inicio, agora)
            pontos += len(pos)
            ocorrencias[v.id] = analisar_veiculo(v, pos, agora, cfg)
            veiculos.append(v)
        cfg = {**cfg, "fonte": {**cfg["fonte"], "tipo": "base"}}
        dados = consolidar(clientes, veiculos, ocorrencias, cfg, agora.isoformat())
        aid = db.gravar_analise(conn, dados, inicio, agora, "finder")
        db.limpar(conn)
    except BaseException as e:
        db.fechar_execucao(conn, exec_id, "erro", mensagem=f"{type(e).__name__}: {e}")
        raise
    r = dados["resumo"][0]
    db.fechar_execucao(conn, exec_id, "ok", pontos, len(veiculos), 0,
                       f"análise {aid}: {r['pct_saudavel']}% saudáveis, {r['equip_criticos']} críticos, "
                       f"{r['ocorrencias']} ocorrências")
    log(f"análise {aid}: {len(veiculos)} equipamentos, {pontos} posições, {r['pct_saudavel']}% saudáveis, "
        f"{r['equip_criticos']} críticos, {r['ocorrencias']} ocorrências, {time.time() - t0:.0f}s")
    return aid


# ------------------------------------------------------------------ CLI
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("comando", choices=["frota", "coletar", "analisar", "tudo", "servico"])
    ap.add_argument("arquivo", nargs="?", help="CSV da frota (comando frota)")
    ap.add_argument("--config", default=AQUI / "config.yaml")
    ap.add_argument("--threads", type=int, help="pedidos simultâneos à API (padrão: config coleta.threads)")
    ap.add_argument("--intervalo", type=float, default=15, help="minutos entre ciclos (comando servico)")
    args = ap.parse_args()

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    cc = cfg.get("coleta", {})
    threads = args.threads or cc.get("threads", 8)
    bruto = bool(cc.get("guardar_bruto", False))

    if args.comando == "frota":
        if not args.arquivo:
            raise SystemExit("Informe o CSV:  python coletor.py frota frota.csv")
        with db.conectar() as conn:
            log(f"frota: {db.carregar_frota_csv(conn, Path(args.arquivo))} veículos gravados/atualizados")
        return

    def ciclo():
        with db.conectar() as conn:
            if args.comando in ("coletar", "tudo", "servico"):
                coletar(cfg, conn, threads, bruto)
            if args.comando in ("analisar", "tudo", "servico"):
                analisar(cfg, conn)

    if args.comando != "servico":
        ciclo()
        return
    log(f"serviço iniciado: um ciclo a cada {args.intervalo:g} min")
    while True:
        t0 = time.time()
        try:
            ciclo()
        except SystemExit:
            raise
        except Exception:
            log("ciclo com erro (tenta de novo no próximo):\n" + traceback.format_exc())
        time.sleep(max(30.0, args.intervalo * 60 - (time.time() - t0)))


if __name__ == "__main__":
    main()
