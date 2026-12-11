"""Base temporária (Postgres/Supabase): frota, posições coletadas e resultados.

A conexão vem de DATABASE_URL (string de conexão do Supabase, modo "Session pooler"
ou conexão direta). O esquema está em supabase/001_base_temporaria.sql.
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path

from .models import Cliente, Equipamento, Posicao, Sensor, Veiculo

COLS_FROTA = ["placa", "cliente_id", "cliente", "nivel", "cidade", "tipo", "ativo",
              "modelo", "firmware", "tensao", "sensores", "imei"]


def conectar():
    import psycopg
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("Defina a variável de ambiente DATABASE_URL com a conexão do Supabase.")
    # prepare_threshold=None: funciona também atrás do pooler do Supabase
    return psycopg.connect(url, prepare_threshold=None)


# ------------------------------------------------------------------ frota
def _sim(x) -> bool:
    return str(x if x is not None else "1").strip().lower() in ("1", "sim", "s", "true", "t", "ativo")


def carregar_frota_csv(conn, caminho: Path) -> int:
    """Grava (ou atualiza) o cadastro da frota a partir do CSV com ';'."""
    linhas = []
    with open(caminho, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f, delimiter=";"):
            if not (r.get("placa") or "").strip():
                continue
            linhas.append((
                r["placa"].strip().upper(), (r.get("cliente_id") or r["cliente"]).strip(), r["cliente"].strip(),
                (r.get("nivel") or "padrao").strip(), (r.get("cidade") or "").strip(),
                (r.get("tipo") or "caminhao").strip(), _sim(r.get("ativo")), (r.get("modelo") or "").strip(),
                (r.get("firmware") or "").strip(), int(r.get("tensao") or 12),
                (r.get("sensores") or "").strip(), (r.get("imei") or "").strip() or None,
            ))
    with conn.cursor() as cur:
        cur.executemany(
            f"insert into iot_frota ({', '.join(COLS_FROTA)}) values ({', '.join(['%s'] * len(COLS_FROTA))}) "
            "on conflict (placa) do update set " +
            ", ".join(f"{c} = excluded.{c}" for c in COLS_FROTA[1:]) + ", atualizado_em = now()",
            linhas)
    conn.commit()
    return len(linhas)


def ler_frota(conn) -> tuple[list[Cliente], list[Veiculo]]:
    clientes: dict[str, Cliente] = {}
    veiculos: list[Veiculo] = []
    with conn.cursor() as cur:
        cur.execute(f"select {', '.join(COLS_FROTA)} from iot_frota order by cliente_id, placa")
        for row in cur.fetchall():
            r = dict(zip(COLS_FROTA, row))
            clientes.setdefault(r["cliente_id"], Cliente(r["cliente_id"], r["cliente"],
                                                         r["nivel"] or "padrao", r["cidade"] or ""))
            sens = [Sensor(*(x.strip().split(":") + ["temperatura"])[:2])
                    for x in (r["sensores"] or "").split(",") if x.strip()]
            veiculos.append(Veiculo(
                id=r["placa"], placa=r["placa"], cliente_id=r["cliente_id"], tipo=r["tipo"] or "caminhao",
                ativo=bool(r["ativo"]),
                equipamento=Equipamento(id=r["imei"] or r["placa"], modelo=r["modelo"] or "",
                                        firmware=r["firmware"] or "", sistema_tensao=int(r["tensao"] or 12),
                                        sensores=sens)))
    return list(clientes.values()), veiculos


# ------------------------------------------------------------------ posições
def ultimo_recebido(conn) -> dict[str, datetime]:
    """Por placa, o maior server_time já gravado (ou gps_time quando não há server_time)."""
    with conn.cursor() as cur:
        cur.execute("select placa, max(coalesce(server_time, gps_time)) from iot_posicoes group by placa")
        return dict(cur.fetchall())


def gravar_posicoes(conn, placa: str, itens: list[tuple[Posicao, dict | None]]) -> int:
    """Insere posições; as que já existem (mesma placa, gps_time e server_time) são ignoradas."""
    if not itens:
        return 0
    linhas = [(placa, p.gps_time, p.server_time, p.lat, p.lon, p.speed, p.ignition, p.satellites,
               p.hdop, p.gsm_signal, p.ext_voltage, p.battery_voltage, p.odometer,
               json.dumps(p.sensors, default=str), None if bruto is None else json.dumps(bruto, default=str))
              for p, bruto in itens]
    with conn.cursor() as cur:
        cur.executemany(
            "insert into iot_posicoes (placa, gps_time, server_time, lat, lon, speed, ignition, satellites, "
            "hdop, gsm_signal, ext_voltage, battery_voltage, odometer, sensores, bruto) "
            "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
            linhas)
        n = cur.rowcount
    conn.commit()
    return max(n, 0)


class DbSource:
    """Mesma interface das outras fontes, lendo frota e posições da base."""

    def __init__(self, conn):
        self.conn = conn
        self._clientes, self._veiculos = ler_frota(conn)

    def clientes(self):
        return self._clientes

    def veiculos(self):
        return iter(self._veiculos)

    def posicoes(self, v: Veiculo, inicio: datetime, fim: datetime) -> list[Posicao]:
        with self.conn.cursor() as cur:
            cur.execute(
                "select gps_time, server_time, lat, lon, speed, ignition, satellites, hdop, gsm_signal, "
                "ext_voltage, battery_voltage, odometer, sensores from iot_posicoes "
                "where placa = %s and gps_time between %s and %s "
                "order by coalesce(server_time, gps_time), id",     # ordem de chegada no servidor
                (v.placa, inicio, fim))
            out = []
            for r in cur.fetchall():
                out.append(Posicao(
                    gps_time=r[0], server_time=r[1] or r[0], lat=r[2], lon=r[3], speed=r[4] or 0.0,
                    ignition=bool(r[5]), satellites=r[6] if r[6] is not None else 0,
                    hdop=r[7] if r[7] is not None else 1.0, gsm_signal=r[8] if r[8] is not None else 5,
                    ext_voltage=r[9] if r[9] is not None else 0.0,
                    battery_voltage=r[10] if r[10] is not None else 4.1, odometer=r[11],
                    sensors=r[12] or {}))
        self.conn.commit()
        return out


# ------------------------------------------------------------------ resultados e registro
def abrir_execucao(conn, etapa: str, data_ref=None) -> int:
    with conn.cursor() as cur:
        cur.execute("insert into iot_coletas (etapa, data_ref, status) values (%s, %s, 'rodando') returning id",
                    (etapa, data_ref))
        i = cur.fetchone()[0]
    conn.commit()
    return i


def fechar_execucao(conn, i: int, status: str, registros=None, placas=None, erros=None, mensagem=None):
    conn.rollback()   # descarta transação pendente de um erro antes de registrar
    with conn.cursor() as cur:
        cur.execute("update iot_coletas set fim = now(), status = %s, registros = %s, placas = %s, "
                    "erros = %s, mensagem = %s where id = %s",
                    (status, registros, placas, erros, (mensagem or "")[:2000] or None, i))
    conn.commit()


def gravar_analise(conn, dados: dict, inicio: datetime, fim: datetime, fonte: str) -> int:
    """Grava todas as tabelas do painel de uma vez; o painel só vê a análise quando fica 'ok'."""
    with conn.cursor() as cur:
        cur.execute("insert into iot_analises (janela_ini, janela_fim, fonte) values (%s, %s, %s) returning id",
                    (inicio, fim, fonte))
        aid = cur.fetchone()[0]
        for tabela, rows in dados.items():
            cur.executemany("insert into iot_resultados (analise_id, tabela, linha) values (%s, %s, %s)",
                            [(aid, tabela, json.dumps(r, ensure_ascii=False, default=str)) for r in rows])
        cur.execute("update iot_analises set status = 'ok', resumo = %s where id = %s",
                    (json.dumps(dados["resumo"][0], default=str), aid))
    conn.commit()
    return aid


def limpar(conn):
    with conn.cursor() as cur:
        cur.execute("select iot_limpar_7_dias()")
    conn.commit()
