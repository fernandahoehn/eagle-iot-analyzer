"""Modelo de dados do Eagle IOT Analyzer."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class Cliente:
    id: str
    nome: str
    nivel: str = "padrao"          # estrategico | padrao | basico
    cidade: str = ""


@dataclass
class Sensor:
    nome: str                       # ex.: temp1, temp2, combustivel, porta
    tipo: str                       # temperatura | combustivel | digital


@dataclass
class Equipamento:
    id: str                         # IMEI
    modelo: str                     # FMC150, FMC650, FMB920...
    firmware: str = ""
    sistema_tensao: int = 12        # 12 ou 24 V
    sensores: list[Sensor] = field(default_factory=list)


@dataclass
class Veiculo:
    id: str
    placa: str
    cliente_id: str
    tipo: str                       # caminhao | carro | moto | empilhadeira
    ativo: bool
    equipamento: Equipamento


@dataclass
class Posicao:
    gps_time: datetime              # hora do fix GPS (quando o ponto aconteceu)
    server_time: datetime           # hora em que o servidor recebeu
    lat: float
    lon: float
    speed: float                    # km/h reportado pelo equipamento
    ignition: bool
    satellites: int = 0
    hdop: float = 1.0
    gsm_signal: int = 5
    ext_voltage: float = 0.0
    battery_voltage: float = 4.1
    odometer: Optional[float] = None   # km
    sensors: dict = field(default_factory=dict)


@dataclass
class Ocorrencia:
    veiculo_id: str
    placa: str
    cliente_id: str
    equipamento_id: str
    modelo: str
    regra: str                      # código da regra (ex.: SEM_POSICAO)
    cenario: str                    # nome legível
    severidade: str                 # critico | alto | medio | baixo
    detalhe: str                    # o que foi visto, com números
    acao: str                       # o que fazer
    responsavel: str                # Engenharia remota | Campo | Cliente | Plataforma
    evidencia: dict = field(default_factory=dict)
