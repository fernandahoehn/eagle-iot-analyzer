"""Testes das regras com casos montados à mão. Rodar: python -m pytest -q"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from analyzer.models import Equipamento, Posicao, Sensor, Veiculo
from analyzer.rules import analisar_veiculo

CFG = yaml.safe_load((Path(__file__).parent.parent / "config.yaml").read_text(encoding="utf-8"))
AGORA = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)


def veic(tipo="caminhao", sensores=(), ativo=True, tensao=24):
    eq = Equipamento("350000000000001", "FMC650", sistema_tensao=tensao,
                     sensores=[Sensor(n, t) for n, t in sensores])
    return Veiculo("V1", "ABC1D23", "C001", tipo, ativo, eq)


def trilha(n=200, passo_min=2, vel=60.0, ign=True, inicio=None, **kw):
    """Trajeto limpo andando para o norte em velocidade constante."""
    inicio = inicio or AGORA - timedelta(minutes=passo_min * n)
    pts, lat, odo = [], -27.0, 1000.0
    for i in range(n):
        t = inicio + timedelta(minutes=passo_min * i)
        pts.append(Posicao(gps_time=t, server_time=t + timedelta(seconds=10), lat=lat, lon=-52.0,
                           speed=vel if ign else 0, ignition=ign, satellites=12, hdop=1.0, gsm_signal=4,
                           ext_voltage=27.5, battery_voltage=4.1, odometer=odo, sensors=dict(kw)))
        d = vel * passo_min / 60 if ign else 0
        lat += d / 111
        odo += d
    return pts


def regras(v, pts):
    return {o.regra: o for o in analisar_veiculo(v, pts, AGORA, CFG)}


def test_trilha_limpa_sem_ocorrencias():
    assert regras(veic(), trilha()) == {}


def test_ativo_sem_posicao_critico():
    r = regras(veic(), [])
    assert r["SEM_POSICAO"].severidade == "critico"


def test_inativo_sem_posicao_ignorado():
    assert "SEM_POSICAO" not in regras(veic(ativo=False), [])


def test_sem_posicao_com_corte_de_energia_vai_para_cliente():
    pts = trilha(inicio=AGORA - timedelta(hours=16), n=100)   # termina ~12,7 h atrás
    pts[-1].ext_voltage = 0
    o = regras(veic(), pts)["SEM_POSICAO"]
    assert o.severidade == "alto" and o.responsavel == "Cliente"


def test_teleport():
    pts = trilha()
    for i in range(20, 120, 20):
        pts[i].lat += 2
    o = regras(veic(), pts)["TELEPORT"]
    assert o.evidencia["saltos"] >= 5


def test_buffer_sobrescreve_posicao_atual():
    pts = trilha()
    for j, p in enumerate(pts[100:110]):          # bloco antigo chega por último
        p.server_time = AGORA + timedelta(seconds=j)
    r = regras(veic(), pts)
    assert r["POSICAO_ATUAL_ERRADA"].severidade == "critico"
    assert "BUFFER" in r


def test_perda_de_sinal_recorrente():
    pts = [p for i, p in enumerate(trilha()) if not (i % 30 < 10 and i > 10)]
    assert "PERDA_SINAL" in regras(veic(), pts)


def test_velocidade_acima_do_limite_fisico():
    pts = trilha()
    pts[50].speed = 255
    pts[51].speed = 190
    o = regras(veic(), pts)["VELOCIDADE_INVALIDA"]
    assert o.evidencia["maxima"] == 255


def test_limite_fisico_empilhadeira():
    pts = trilha(vel=10)
    pts[30].speed = 55
    assert "VELOCIDADE_INVALIDA" in regras(veic("empilhadeira", tensao=12), pts)


def test_sensor_mudo_e_codigo_de_erro():
    v = veic(sensores=[("temp1", "temperatura"), ("temp2", "temperatura")])
    pts = trilha(temp1=-127)
    r = analisar_veiculo(v, pts, AGORA, CFG)
    regs = {(o.regra, o.evidencia.get("sensor")) for o in r}
    assert ("SENSOR_MUDO", "temp2") in regs
    assert ("SENSOR_ERRO", "temp1") in regs


def test_corte_de_energia_e_bateria_interna():
    pts = trilha()
    for i in (30, 31, 90, 150):
        pts[i].ext_voltage = 0
    for p in pts[-10:]:
        p.battery_voltage = 3.4
    r = regras(veic(), pts)
    assert "CORTE_ENERGIA" in r and "BATERIA_INTERNA" in r


def test_gps_congelado():
    pts = trilha()
    for p in pts[50:70]:
        p.lat = pts[50].lat
    assert "GPS_CONGELADO" in regras(veic(), pts)


def test_movimento_com_ignicao_desligada():
    pts = trilha()
    for p in pts[40:60]:
        p.ignition = False
    assert "IGNICAO_OFF_MOVIMENTO" in regras(veic(), pts)


def test_odometro_regride():
    pts = trilha()
    for p in pts[100:]:
        p.odometer -= 500
    assert "ODOMETRO" in regras(veic(), pts)
