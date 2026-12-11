"""Consolida as ocorrências em saúde por equipamento, prioridade por cliente
e arquivos de saída (JSON para o dashboard, CSV para a equipe)."""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from dataclasses import asdict
from pathlib import Path

from .models import Cliente, Ocorrencia, Veiculo

SEV_ORDEM = {"critico": 0, "alto": 1, "medio": 2, "baixo": 3}
SEV_NOME = {"critico": "Crítico", "alto": "Alto", "medio": "Médio", "baixo": "Baixo"}


def penalidade(ocs: list[Ocorrencia], pesos: dict) -> int:
    return min(100, sum(pesos[o.severidade] for o in ocs))


def status_equip(ocs: list[Ocorrencia]) -> str:
    if any(o.severidade == "critico" for o in ocs):
        return "Crítico"
    if any(o.severidade == "alto" for o in ocs):
        return "Alto"
    if ocs:
        return "Atenção"
    return "OK"


def consolidar(clientes: list[Cliente], veiculos: list[Veiculo],
               ocorrencias: dict[str, list[Ocorrencia]], cfg: dict, gerado_em: str):
    pesos = cfg["severidade_peso"]
    nivel_peso = cfg["nivel_cliente_peso"]
    nome_cli = {c.id: c.nome for c in clientes}

    # ---------- equipamentos
    equip_rows = []
    for v in veiculos:
        ocs = ocorrencias.get(v.id, [])
        pen = penalidade(ocs, pesos)
        equip_rows.append({
            "cliente_id": v.cliente_id, "cliente": nome_cli[v.cliente_id], "veiculo_id": v.id,
            "placa": v.placa, "tipo": v.tipo, "ativo": v.ativo, "equipamento": v.equipamento.id,
            "modelo": v.equipamento.modelo, "firmware": v.equipamento.firmware,
            "saude": 100 - pen, "status": status_equip(ocs), "ocorrencias": len(ocs),
            "cenarios": "; ".join(sorted({o.cenario for o in ocs})),
        })

    # ---------- ocorrências
    oc_rows = []
    for v in veiculos:
        for o in ocorrencias.get(v.id, []):
            d = asdict(o)
            d["evidencia"] = json.dumps(d["evidencia"], ensure_ascii=False)
            d["cliente"] = nome_cli[o.cliente_id]
            d["severidade_nome"] = SEV_NOME[o.severidade]
            d["sev_ordem"] = SEV_ORDEM[o.severidade]
            oc_rows.append(d)
    oc_rows.sort(key=lambda r: (r["sev_ordem"], r["cliente"], r["placa"]))
    for i, r in enumerate(oc_rows, 1):
        r["id"] = f"OC{i:05d}"

    # ---------- clientes
    por_cli = defaultdict(list)
    for e in equip_rows:
        por_cli[e["cliente_id"]].append(e)
    oc_cli = defaultdict(list)
    for r in oc_rows:
        oc_cli[r["cliente_id"]].append(r)

    cli_rows = []
    for c in clientes:
        eqs = por_cli[c.id]
        ativos = [e for e in eqs if e["ativo"]]
        ocs = oc_cli[c.id]
        sev = Counter(r["severidade"] for r in ocs)
        graves = [e for e in ativos if e["status"] in ("Crítico", "Alto")]
        afetados = [e for e in eqs if e["ocorrencias"]]
        n = max(1, len(ativos))
        impacto = 100 * len(graves) / n
        gravidade = sum(100 - e["saude"] for e in ativos) / n
        volume = min(100, 50 * math.log10(len(graves) + 1))   # 100 = 100+ equipamentos graves
        base = 0.5 * impacto + 0.3 * gravidade + 0.2 * volume
        prioridade = round(base * nivel_peso.get(c.nivel, 0.7), 1)
        cen = Counter(r["cenario"] for r in ocs if r["severidade"] in ("critico", "alto"))
        resp = Counter(r["responsavel"] for r in ocs)
        cli_rows.append({
            "cliente_id": c.id, "cliente": c.nome, "nivel": c.nivel, "cidade": c.cidade,
            "frota": len(eqs), "ativos": len(ativos),
            "saudaveis": sum(1 for e in ativos if e["status"] == "OK"),
            "pct_saudavel": round(100 * sum(1 for e in ativos if e["status"] == "OK") / n, 1),
            "equip_graves": len(graves), "equip_afetados": len(afetados),
            "criticos": sev["critico"], "altos": sev["alto"], "medios": sev["medio"], "baixos": sev["baixo"],
            "principal_cenario": cen.most_common(1)[0][0] if cen else "",
            "impacto": round(impacto, 1), "gravidade": round(gravidade, 1), "volume": round(volume, 1),
            "prioridade": prioridade,
            "acoes_campo": resp["Campo"], "acoes_remotas": resp["Engenharia remota"],
            "acoes_cliente": resp["Cliente"], "acoes_plataforma": resp["Plataforma"],
            "pauta_cliente": pauta_cliente(ocs),
        })
    cli_rows.sort(key=lambda r: -r["prioridade"])
    for i, r in enumerate(cli_rows, 1):
        r["rank"] = i
        r["faixa"] = "P1" if r["prioridade"] >= 25 else "P2" if r["prioridade"] >= 12 else "P3"

    # ---------- cenários
    cen_rows = []
    agrup = defaultdict(list)
    for r in oc_rows:
        agrup[r["cenario"]].append(r)
    for cen, rs in agrup.items():
        s = Counter(r["severidade"] for r in rs)
        cen_rows.append({
            "cenario": cen, "regra": rs[0]["regra"], "ocorrencias": len(rs),
            "equipamentos": len({r["veiculo_id"] for r in rs}),
            "clientes": len({r["cliente_id"] for r in rs}),
            "criticos": s["critico"], "altos": s["alto"], "medios": s["medio"],
            "responsavel": Counter(r["responsavel"] for r in rs).most_common(1)[0][0],
        })
    cen_rows.sort(key=lambda r: (-r["criticos"], -r["altos"], -r["ocorrencias"]))

    # ---------- resumo
    ativos = [e for e in equip_rows if e["ativo"]]
    resumo = [{
        "gerado_em": gerado_em, "janela_horas": cfg["fonte"]["janela_horas"],
        "fonte": cfg["fonte"]["tipo"], "clientes": len(clientes),
        "equipamentos": len(equip_rows), "ativos": len(ativos),
        "saudaveis": sum(1 for e in ativos if e["status"] == "OK"),
        "pct_saudavel": round(100 * sum(1 for e in ativos if e["status"] == "OK") / max(1, len(ativos)), 1),
        "equip_criticos": sum(1 for e in ativos if e["status"] == "Crítico"),
        "equip_altos": sum(1 for e in ativos if e["status"] == "Alto"),
        "ocorrencias": len(oc_rows),
        "clientes_p1": sum(1 for r in cli_rows if r["faixa"] == "P1"),
    }]
    resp_rows = [{"responsavel": k, "ocorrencias": v,
                  "criticos": sum(1 for r in oc_rows if r["responsavel"] == k and r["severidade"] == "critico")}
                 for k, v in Counter(r["responsavel"] for r in oc_rows).most_common()]
    return {"resumo": resumo, "clientes": cli_rows, "cenarios": cen_rows,
            "ocorrencias": oc_rows, "equipamentos": equip_rows, "responsaveis": resp_rows}


def pauta_cliente(ocs: list[dict]) -> str:
    """Texto curto para a conversa com o cliente: só o que depende dele ou de visita."""
    itens = []
    sem = [r for r in ocs if r["regra"] == "SEM_POSICAO" and r["severidade"] in ("critico", "alto")]
    if sem:
        energia = sum(1 for r in sem if r["responsavel"] == "Cliente")
        t = f"{len(sem)} veículos ativos sem posição"
        if energia:
            t += f" ({energia} com indício de bateria desligada/corte)"
        itens.append(t + ": confirmar situação dos veículos")
    campo = {r["veiculo_id"] for r in ocs if r["responsavel"] == "Campo" and r["severidade"] in ("critico", "alto")}
    if campo:
        itens.append(f"{len(campo)} veículos precisam de visita técnica: pedir agenda")
    corte = sum(1 for r in ocs if r["regra"] == "CORTE_ENERGIA")
    if corte:
        itens.append(f"{corte} veículos com cortes de alimentação: checar chave geral/violação")
    vel = sum(1 for r in ocs if r["regra"] == "VELOCIDADE_INVALIDA")
    if vel:
        itens.append(f"{vel} veículos com excessos de velocidade falsos: avisar que serão desconsiderados")
    sens = sum(1 for r in ocs if r["regra"].startswith("SENSOR"))
    if sens:
        itens.append(f"{sens} sensores com falha: dados de temperatura/combustível não confiáveis")
    return " | ".join(itens)


def salvar(dados: dict, pasta: Path, meta: list):
    pasta.mkdir(parents=True, exist_ok=True)
    for nome, rows in dados.items():
        (pasta / f"{nome}.json").write_text(
            json.dumps({"rows": rows, "meta": meta}, ensure_ascii=False, default=str), encoding="utf-8")
        if rows:
            with open(pasta / f"{nome}.csv", "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter=";")
                w.writeheader()
                w.writerows(rows)
