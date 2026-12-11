"""Regras de diagnóstico.

Cada regra recebe um veículo, as posições do período (na ordem em que o
servidor recebeu) e a configuração, e devolve uma lista de Ocorrencia.
Para criar uma regra nova: escreva a função e adicione em REGRAS no final.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from statistics import mean

from .models import Ocorrencia, Posicao, Veiculo


# ---------------------------------------------------------------- utilitários
def km_entre(a: Posicao, b: Posicao) -> float:
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp = p2 - p1
    dl = math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def horas(td: timedelta) -> float:
    return td.total_seconds() / 3600


def _oc(v: Veiculo, regra, cenario, sev, detalhe, acao, resp, **evid) -> Ocorrencia:
    return Ocorrencia(
        veiculo_id=v.id, placa=v.placa, cliente_id=v.cliente_id,
        equipamento_id=v.equipamento.id, modelo=v.equipamento.modelo,
        regra=regra, cenario=cenario, severidade=sev, detalhe=detalhe,
        acao=acao, responsavel=resp, evidencia=evid,
    )


def por_gps(pos: list[Posicao]) -> list[Posicao]:
    return sorted(pos, key=lambda p: p.gps_time)


# ---------------------------------------------------------------- regras
def sem_posicao(v: Veiculo, pos: list[Posicao], agora: datetime, cfg: dict):
    """Veículo ativo cujo rastreador não manda posição."""
    if not v.ativo:
        return []
    c = cfg["regras"]["sem_posicao"]
    if not pos:
        return [_oc(v, "SEM_POSICAO", "Ativo sem posição", "critico",
                    f"Nenhuma posição recebida nas últimas {cfg['fonte']['janela_horas']} h.",
                    "Verificar chip/APN e alimentação; agendar visita técnica se não responder a comando.",
                    "Campo", horas_sem=None)]
    ultima = max(pos, key=lambda p: p.server_time)
    h = horas(agora - ultima.server_time)
    if h < c["medio_h"]:
        return []
    sev = "critico" if h >= c["critico_h"] else "alto" if h >= c["alto_h"] else "medio"
    # pista da causa, pelo último pacote recebido
    if ultima.ext_voltage < 1:
        causa = "último pacote já veio sem alimentação externa (corte de energia/bateria desligada ou violação)"
        acao, resp = "Contatar o cliente: confirmar se o veículo está com bateria desligada ou em oficina; se não, suspeita de violação.", "Cliente"
    elif ultima.gsm_signal <= 1:
        causa = "último pacote com sinal GSM muito fraco (provável área sem cobertura)"
        acao, resp = "Aguardar retorno à cobertura; se passar do limite crítico, checar chip/operadora.", "Engenharia remota"
    elif ultima.battery_voltage < cfg["regras"]["energia"]["bateria_interna_min_v"]:
        causa = "bateria interna do rastreador já estava baixa"
        acao, resp = "Enviar técnico para checar alimentação e bateria interna.", "Campo"
    else:
        causa = "último pacote normal; parada sem causa aparente (chip, operadora ou travamento)"
        acao, resp = "Enviar comando de reset/getinfo; checar chip na operadora; se não responder, visita técnica.", "Engenharia remota"
    return [_oc(v, "SEM_POSICAO", "Ativo sem posição", sev,
                f"Sem posição há {h:.1f} h; {causa}.", acao, resp,
                horas_sem=round(h, 1), ultima_tensao=ultima.ext_voltage, ultimo_gsm=ultima.gsm_signal)]


def teleport(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Saltos de posição impossíveis (deslocamento acima da velocidade possível)."""
    c = cfg["regras"]["teleport"]
    pts = por_gps(pos)
    saltos, maior = 0, 0.0
    for a, b in zip(pts, pts[1:]):
        dt = horas(b.gps_time - a.gps_time)
        d = km_entre(a, b)
        if d < c["distancia_min_km"]:
            continue
        vel = d / dt if dt > 0 else float("inf")
        if vel > c["velocidade_implicita_kmh"]:
            saltos += 1
            maior = max(maior, d)
    if saltos < c["alto_qtd"]:
        return []
    sev = "critico" if saltos >= c["critico_qtd"] else "alto"
    return [_oc(v, "TELEPORT", "Teleport (salto de posição)", sev,
                f"{saltos} saltos impossíveis no período; maior salto {maior:.0f} km.",
                "Checar antena GPS e filtro de posição (static navigation / filtro de HDOP) na configuração.",
                "Engenharia remota", saltos=saltos, maior_km=round(maior, 1))]


def buffer(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Buffer errado: posições antigas chegando atrasadas ou fora de ordem,
    a ponto de a 'posição atual' exibida não ser a mais recente."""
    c = cfg["regras"]["buffer"]
    if len(pos) < 5:
        return []
    recebidos = sorted(pos, key=lambda p: p.server_time)
    atraso = timedelta(minutes=c["atraso_min"])
    atrasados = sum(1 for p in recebidos if p.server_time - p.gps_time > atraso)
    pct = 100 * atrasados / len(recebidos)
    fora_ordem, maior_gps = 0, recebidos[0].gps_time
    for p in recebidos[1:]:
        if p.gps_time < maior_gps - timedelta(minutes=1):
            fora_ordem += 1
        maior_gps = max(maior_gps, p.gps_time)
    ultimo_recebido = recebidos[-1]
    atual_errada = ultimo_recebido.gps_time < maior_gps - timedelta(minutes=5)

    oc = []
    if atual_errada:
        defas = (maior_gps - ultimo_recebido.gps_time).total_seconds() / 60
        oc.append(_oc(v, "POSICAO_ATUAL_ERRADA", "Buffer sobrescrevendo a posição atual", "critico",
                      f"O último pacote recebido é {defas:.0f} min mais velho que outro já recebido: "
                      "a plataforma mostra posição antiga como atual.",
                      "Configurar envio de registros mais novos primeiro (ordenação do buffer) e "
                      "a plataforma para usar a maior data GPS como posição atual.",
                      "Plataforma", defasagem_min=round(defas)))
    if pct >= c["pct_alto"] or fora_ordem >= c["fora_ordem_alto_qtd"]:
        oc.append(_oc(v, "BUFFER", "Buffer atrasado / fora de ordem", "alto",
                      f"{pct:.0f}% dos pontos chegaram com mais de {c['atraso_min']} min de atraso; "
                      f"{fora_ordem} pontos fora de ordem.",
                      "Revisar parâmetros de envio (período de envio, registros por pacote, ordenação) e cobertura GSM da rota.",
                      "Engenharia remota", pct_atrasado=round(pct, 1), fora_ordem=fora_ordem))
    return oc


def perda_sinal(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Lacunas recorrentes de comunicação com ignição ligada."""
    c = cfg["regras"]["perda_sinal"]
    pts = por_gps(pos)
    lim = timedelta(minutes=c["lacuna_min"])
    lacunas = [b.gps_time - a.gps_time for a, b in zip(pts, pts[1:])
               if a.ignition and b.ignition and b.gps_time - a.gps_time > lim]
    if len(lacunas) < c["alto_qtd"]:
        return []
    sev = "critico" if len(lacunas) >= c["critico_qtd"] else "alto"
    total_h = sum(horas(l) for l in lacunas)
    return [_oc(v, "PERDA_SINAL", "Perda de sinal recorrente", sev,
                f"{len(lacunas)} lacunas acima de {c['lacuna_min']} min com ignição ligada "
                f"({total_h:.1f} h sem registro).",
                "Checar se o equipamento grava em memória sem GSM (deveria descarregar depois); "
                "se não grava, é falha de registro: revisar configuração ou trocar o equipamento.",
                "Engenharia remota", lacunas=len(lacunas), horas_sem_registro=round(total_h, 1))]


def velocidade(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Excesso de velocidade falso: acima do limite físico, divergente do
    deslocamento real ou com veículo parado e ignição desligada."""
    c = cfg["regras"]["velocidade"]
    lim = c["limite_fisico_kmh"].get(v.tipo, 200)
    pts = por_gps(pos)
    acima = [p.speed for p in pts if p.speed > lim]
    diverg = 0
    for a, b in zip(pts, pts[1:]):
        dt = horas(b.gps_time - a.gps_time)
        if 0 < dt < 0.1:  # só pares próximos (até 6 min)
            calc = km_entre(a, b) / dt
            if b.speed <= lim and b.speed - calc > c["divergencia_kmh"]:
                diverg += 1
    parado = 0
    for a, b in zip(pts, pts[1:]):
        if not b.ignition and b.speed > c["parado_ignicao_off_kmh"] and km_entre(a, b) < 0.05:
            parado += 1
    oc = []
    if acima:
        oc.append(_oc(v, "VELOCIDADE_INVALIDA", "Excesso de velocidade falso", "alto",
                      f"{len(acima)} registros acima do limite físico de {lim} km/h para {v.tipo} "
                      f"(máx. {max(acima):.0f} km/h).",
                      "Descartar esses eventos de excesso nos relatórios do cliente; revisar fonte de velocidade "
                      "(GPS x CAN x pulso) e o fator de calibração.",
                      "Engenharia remota", registros=len(acima), maxima=round(max(acima))))
    if diverg >= c["divergencia_qtd_alto"] or parado >= c["divergencia_qtd_alto"]:
        oc.append(_oc(v, "VELOCIDADE_DIVERGENTE", "Velocidade incoerente com o deslocamento", "medio",
                      f"{diverg} pontos com velocidade bem acima do deslocamento real; "
                      f"{parado} pontos com velocidade e ignição desligada sem sair do lugar.",
                      "Checar calibração da velocidade CAN/pulso e o filtro de deriva do GPS parado.",
                      "Engenharia remota", divergentes=diverg, parado_com_vel=parado))
    return oc


def sensores(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Sensores instalados que não reportam, reportam código de erro ou valor fora de faixa."""
    c = cfg["regras"]["sensor"]
    oc = []
    if not v.equipamento.sensores or not pos:
        return oc
    pts = por_gps(pos)
    for s in v.equipamento.sensores:
        valores = [p.sensors.get(s.nome) for p in pts]
        validos = [x for x in valores if x is not None]
        nome = f"{s.nome} ({s.tipo})"
        if not validos:
            oc.append(_oc(v, "SENSOR_MUDO", "Sensor sem reportar", "alto",
                          f"Sensor {nome} configurado mas sem nenhum valor no período.",
                          "Checar cabo/conector e a configuração da entrada no equipamento.",
                          "Campo", sensor=s.nome))
            continue
        erros = [x for x in validos if x in c["valores_erro"]]
        faixa = c["faixa"].get(s.tipo)
        fora = [x for x in validos if faixa and not (faixa[0] <= x <= faixa[1]) and x not in c["valores_erro"]]
        pct_erro = 100 * (len(erros) + len(fora)) / len(validos)
        congelado = s.tipo != "digital" and len(validos) > 30 and len(set(validos)) == 1
        if pct_erro >= 20:
            amostra = erros[0] if erros else fora[0]
            oc.append(_oc(v, "SENSOR_ERRO", "Sensor com leitura inválida", "alto",
                          f"Sensor {nome}: {pct_erro:.0f}% das leituras com erro ou fora de faixa (ex.: {amostra}).",
                          "Valor típico de sensor desconectado ou em curto: visita técnica para trocar/refazer conexão.",
                          "Campo", sensor=s.nome, pct_erro=round(pct_erro), exemplo=amostra))
        elif congelado:
            oc.append(_oc(v, "SENSOR_CONGELADO", "Sensor com valor congelado", "medio",
                          f"Sensor {nome} repete o mesmo valor ({validos[0]}) em todo o período.",
                          "Conferir com o cliente se o valor é real; se não, checar sensor e entrada analógica.",
                          "Engenharia remota", sensor=s.nome, valor=validos[0]))
        # buraco de valores no meio do período
        maior_buraco, inicio = timedelta(0), None
        for p in pts:
            if p.sensors.get(s.nome) is None:
                inicio = inicio or p.gps_time
            elif inicio:
                maior_buraco = max(maior_buraco, p.gps_time - inicio)
                inicio = None
        if inicio:
            maior_buraco = max(maior_buraco, pts[-1].gps_time - inicio)
        if maior_buraco.total_seconds() / 60 >= c["minutos_sem_valor_alto"] and validos:
            oc.append(_oc(v, "SENSOR_INTERMITENTE", "Sensor intermitente", "medio",
                          f"Sensor {nome} ficou {horas(maior_buraco):.1f} h seguidas sem valor.",
                          "Mau contato provável: checar conector e chicote na próxima visita.",
                          "Campo", sensor=s.nome, horas=round(horas(maior_buraco), 1)))
    return oc


def energia(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Corte de alimentação, tensão fora da faixa e bateria interna baixa."""
    c = cfg["regras"]["energia"]
    if not pos:
        return []
    pts = por_gps(pos)
    faixa = c["sistema_24v"] if v.equipamento.sistema_tensao == 24 else c["sistema_12v"]
    cortes = sum(1 for a, b in zip(pts, pts[1:]) if a.ext_voltage >= 1 and b.ext_voltage < 1)
    ligados = [p.ext_voltage for p in pts if p.ext_voltage >= 1]
    fora = [x for x in ligados if not (faixa[0] <= x <= faixa[1])]
    bat_baixa = [p.battery_voltage for p in pts if p.battery_voltage < c["bateria_interna_min_v"]]
    oc = []
    if cortes >= c["corte_qtd_alto"]:
        oc.append(_oc(v, "CORTE_ENERGIA", "Corte de alimentação", "alto",
                      f"{cortes} cortes de alimentação externa no período.",
                      "Pode ser violação, chave geral ou mau contato no positivo: confirmar com o cliente e revisar instalação.",
                      "Cliente", cortes=cortes))
    if ligados and len(fora) / len(ligados) >= 0.3:
        oc.append(_oc(v, "TENSAO_FORA", "Tensão fora da faixa", "medio",
                      f"{100*len(fora)/len(ligados):.0f}% das leituras fora de {faixa[0]}–{faixa[1]} V "
                      f"(média {mean(fora):.1f} V; sistema {v.equipamento.sistema_tensao} V).",
                      "Checar bateria/alternador do veículo ou se o equipamento está no sistema de tensão certo.",
                      "Cliente", media=round(mean(fora), 1)))
    if len(bat_baixa) >= 3:
        oc.append(_oc(v, "BATERIA_INTERNA", "Bateria interna baixa", "medio",
                      f"Bateria interna abaixo de {c['bateria_interna_min_v']} V em {len(bat_baixa)} registros "
                      f"(mín. {min(bat_baixa):.2f} V).",
                      "Programar troca da bateria interna: sem ela o rastreador para no primeiro corte de energia.",
                      "Campo", minima=round(min(bat_baixa), 2)))
    return oc


def gps_gsm(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Qualidade de GPS, posição congelada e sinal GSM."""
    cg, cs = cfg["regras"]["gps"], cfg["regras"]["gsm"]
    if len(pos) < 10:
        return []
    pts = por_gps(pos)
    ruins = sum(1 for p in pts if p.satellites < cg["satelites_min"] or p.hdop > cg["hdop_max"])
    pct = 100 * ruins / len(pts)
    oc = []
    if pct >= cg["pct_ruim_medio"]:
        sev = "alto" if pct >= cg["pct_ruim_alto"] else "medio"
        oc.append(_oc(v, "GPS_RUIM", "GPS com sinal ruim", sev,
                      f"{pct:.0f}% dos pontos com menos de {cg['satelites_min']} satélites ou HDOP acima de {cg['hdop_max']}.",
                      "Antena GPS mal posicionada ou danificada: revisar instalação (antena sob metal/película).",
                      "Campo", pct_ruim=round(pct)))
    # posição congelada: ignição ligada, odômetro andando, lat/lon parados
    seq_ini, maior = None, timedelta(0)
    for a, b in zip(pts, pts[1:]):
        congelado = (b.ignition and a.lat == b.lat and a.lon == b.lon
                     and a.odometer is not None and b.odometer is not None and b.odometer - a.odometer > 0.2)
        if congelado:
            seq_ini = seq_ini or a.gps_time
            maior = max(maior, b.gps_time - seq_ini)
        else:
            seq_ini = None
    if maior.total_seconds() / 60 >= cg["congelado_min"]:
        oc.append(_oc(v, "GPS_CONGELADO", "Posição congelada", "alto",
                      f"Posição parada por {maior.total_seconds()/60:.0f} min enquanto o odômetro avançava.",
                      "Módulo GPS travado: enviar reset remoto; se repetir, trocar o equipamento.",
                      "Engenharia remota", minutos=round(maior.total_seconds() / 60)))
    fracos = sum(1 for p in pts if p.gsm_signal < cs["sinal_min"])
    pct_g = 100 * fracos / len(pts)
    if pct_g >= cs["pct_fraco_medio"]:
        oc.append(_oc(v, "GSM_FRACO", "Sinal GSM fraco", "medio",
                      f"{pct_g:.0f}% dos pontos com sinal GSM abaixo de {cs['sinal_min']} (escala 0–5).",
                      "Avaliar troca de operadora/chip multi-operadora ou reposicionar o equipamento.",
                      "Engenharia remota", pct_fraco=round(pct_g)))
    return oc


def ignicao_odometro(v: Veiculo, pos: list[Posicao], agora, cfg):
    """Ignição incoerente com o movimento e odômetro que salta ou regride."""
    ci, co = cfg["regras"]["ignicao"], cfg["regras"]["odometro"]
    if len(pos) < 10:
        return []
    pts = por_gps(pos)
    oc = []
    km_off = sum(km_entre(a, b) for a, b in zip(pts, pts[1:])
                 if not a.ignition and not b.ignition and b.speed > 10)
    if km_off >= ci["movimento_ignicao_off_km"]:
        oc.append(_oc(v, "IGNICAO_OFF_MOVIMENTO", "Movimento com ignição desligada", "alto",
                      f"{km_off:.0f} km percorridos com ignição desligada.",
                      "Fio de ignição solto ou ligado no lugar errado; se a instalação estiver certa, pode ser reboque: confirmar com o cliente.",
                      "Campo", km=round(km_off, 1)))
    # ignição sempre ligada sem deslocar
    if all(p.ignition for p in pts):
        dur = horas(pts[-1].gps_time - pts[0].gps_time)
        desloc = sum(km_entre(a, b) for a, b in zip(pts, pts[1:]))
        if dur >= ci["ligada_continua_h"] and desloc < 5:
            oc.append(_oc(v, "IGNICAO_CONSTANTE", "Ignição sempre ligada", "medio",
                          f"Ignição ligada por {dur:.0f} h seguidas sem deslocamento ({desloc:.1f} km).",
                          "Fio de ignição provavelmente no positivo constante: corrigir na próxima visita (afeta horímetro e alertas).",
                          "Campo", horas=round(dur)))
    regride, saltos = 0, 0
    for a, b in zip(pts, pts[1:]):
        if a.odometer is None or b.odometer is None:
            continue
        delta = b.odometer - a.odometer
        if delta < -0.5:
            regride += 1
        elif delta - km_entre(a, b) > co["salto_km"]:
            saltos += 1
    if regride or saltos:
        oc.append(_oc(v, "ODOMETRO", "Odômetro inconsistente", "medio",
                      f"Odômetro regrediu {regride}x e saltou {saltos}x além do deslocamento real.",
                      "Checar fonte do odômetro (GPS x CAN) e se houve reset/troca de equipamento sem ajuste.",
                      "Engenharia remota", regressoes=regride, saltos=saltos))
    return oc


REGRAS = [sem_posicao, teleport, buffer, perda_sinal, velocidade,
          sensores, energia, gps_gsm, ignicao_odometro]


def analisar_veiculo(v: Veiculo, pos: list[Posicao], agora: datetime, cfg: dict) -> list[Ocorrencia]:
    oc: list[Ocorrencia] = []
    for regra in REGRAS:
        oc.extend(regra(v, pos, agora, cfg))
    return oc
