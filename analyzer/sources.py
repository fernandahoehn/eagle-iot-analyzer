"""Fontes de dados: API do sistema Eagle e simulador.

As duas expõem a mesma interface:
    clientes() -> list[Cliente]
    veiculos() -> iterável de Veiculo
    posicoes(veiculo, inicio, fim) -> list[Posicao]
O motor lê um veículo por vez, então a memória fica estável com 10 mil equipamentos.
"""
from __future__ import annotations

import csv
import math
import os
import random
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .models import Cliente, Equipamento, Posicao, Sensor, Veiculo


# ============================================================ API Eagle
class ApiSource:
    """Lê clientes, veículos e posições da API da plataforma Eagle.

    Os caminhos e os nomes de campo vêm do config.yaml (seção api), então
    adaptar à API real é ajustar o mapeamento, não o código.
    """

    def __init__(self, cfg: dict):
        import requests  # só exigido no modo api
        self.cfg = cfg["api"]
        self.s = requests.Session()
        token = os.environ.get(self.cfg["token_env"], "")
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"
        self._clientes: list[Cliente] | None = None

    def _get_paginado(self, caminho: str) -> list[dict]:
        url = self.cfg["base_url"].rstrip("/") + caminho
        itens, pagina = [], 1
        while True:
            sep = "&" if "?" in url else "?"
            r = self.s.get(f"{url}{sep}page={pagina}&per_page={self.cfg['pagina_tamanho']}",
                           timeout=self.cfg["timeout_s"])
            r.raise_for_status()
            corpo = r.json()
            lote = corpo if isinstance(corpo, list) else corpo.get("data", [])
            itens.extend(lote)
            tem_mais = isinstance(corpo, dict) and (corpo.get("next_page_url") or corpo.get("next"))
            if not tem_mais or not lote:
                return itens
            pagina += 1

    def clientes(self) -> list[Cliente]:
        if self._clientes is None:
            self._clientes = [
                Cliente(id=str(c["id"]), nome=c.get("nome") or c.get("razao_social", ""),
                        nivel=c.get("nivel", "padrao"), cidade=c.get("cidade", ""))
                for c in self._get_paginado(self.cfg["endpoints"]["clientes"])
            ]
        return self._clientes

    def veiculos(self):
        for c in self.clientes():
            for v in self._get_paginado(self.cfg["endpoints"]["veiculos"].format(cliente_id=c.id)):
                eq = v.get("equipamento") or {}
                yield Veiculo(
                    id=str(v["id"]), placa=v.get("placa", ""), cliente_id=c.id,
                    tipo=v.get("tipo", "caminhao"), ativo=bool(v.get("ativo", True)),
                    equipamento=Equipamento(
                        id=str(eq.get("imei", eq.get("id", ""))), modelo=eq.get("modelo", ""),
                        firmware=eq.get("firmware", ""), sistema_tensao=int(eq.get("tensao", 12)),
                        sensores=[Sensor(s["nome"], s.get("tipo", "temperatura")) for s in eq.get("sensores", [])],
                    ),
                )

    def posicoes(self, v: Veiculo, inicio: datetime, fim: datetime) -> list[Posicao]:
        caminho = self.cfg["endpoints"]["posicoes"].format(
            equipamento_id=v.equipamento.id, inicio=inicio.isoformat(), fim=fim.isoformat())
        m = self.cfg["campos_posicao"]
        out = []
        for p in self._get_paginado(caminho):
            def g(k, d=None):
                return p.get(m[k], d)
            out.append(Posicao(
                gps_time=_dt(g("gps_time")), server_time=_dt(g("server_time")),
                lat=float(g("lat")), lon=float(g("lon")), speed=float(g("speed", 0) or 0),
                ignition=bool(g("ignition", False)), satellites=int(g("satellites", 0) or 0),
                hdop=float(g("hdop", 1) or 1), gsm_signal=int(g("gsm_signal", 5) or 0),
                ext_voltage=float(g("ext_voltage", 0) or 0), battery_voltage=float(g("battery_voltage", 4.1) or 0),
                odometer=None if g("odometer") is None else float(g("odometer")),
                sensors=g("sensors", {}) or {},
            ))
        return out


def _dt(x) -> datetime:
    d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ============================================================ Finder (histórico por placa e dia)
class FinderSource:
    """API finder-historico-posicoes: POST {chave, data, placa, lista_unica}.

    Devolve posições de uma placa num dia, então a janela é percorrida dia a dia.
    O cadastro (placa, cliente, tipo...) vem de um CSV até existir um endpoint de frota.
    """

    def __init__(self, cfg: dict, base: Path | None):
        import requests
        self.cfg = cfg["finder"]
        self.chave = os.environ.get(self.cfg["chave_env"], "")
        if not self.chave:
            raise SystemExit(f"Defina a variável de ambiente {self.cfg['chave_env']} com a chave da API.")
        self._local = threading.local()   # uma sessão HTTP por thread (o coletor busca em paralelo)
        self.fuso = ZoneInfo(self.cfg.get("fuso", "America/Sao_Paulo"))
        self._clientes: dict[str, Cliente] = {}
        self._veiculos: list[Veiculo] = []
        if base is not None:
            self._ler_frota(base / self.cfg["frota_csv"])

    def _ler_frota(self, caminho: Path):
        with open(caminho, encoding="utf-8-sig") as f:
            for i, r in enumerate(csv.DictReader(f, delimiter=";"), 1):
                cid = r.get("cliente_id") or r["cliente"]
                self._clientes.setdefault(cid, Cliente(cid, r["cliente"], r.get("nivel") or "padrao"))
                sens = [Sensor(*(x.split(":") + ["temperatura"])[:2])
                        for x in (r.get("sensores") or "").split(",") if x.strip()]
                self._veiculos.append(Veiculo(
                    id=r["placa"], placa=r["placa"], cliente_id=cid, tipo=r.get("tipo") or "caminhao",
                    ativo=(r.get("ativo") or "1").strip().lower() in ("1", "sim", "s", "true", "ativo"),
                    equipamento=Equipamento(id=r.get("imei") or r["placa"], modelo=r.get("modelo", ""),
                                            sistema_tensao=int(r.get("tensao") or 12), sensores=sens)))

    def clientes(self):
        return list(self._clientes.values())

    def veiculos(self):
        return iter(self._veiculos)

    def _pedir(self, placa: str, dia: str) -> list[dict]:
        import requests
        s = getattr(self._local, "s", None)
        if s is None:
            s = self._local.s = requests.Session()
        for tentativa in range(4):
            try:
                r = s.post(os.environ.get("FINDER_URL") or self.cfg["url"], timeout=self.cfg["timeout_s"],
                           json={"chave": self.chave, "data": dia, "placa": placa, "lista_unica": False})
            except requests.ConnectionError:
                if tentativa == 3:
                    raise
                time.sleep(2 ** tentativa)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and tentativa < 3:
                time.sleep(2 ** tentativa)
                continue
            break
        if r.status_code == 404:
            return []
        r.raise_for_status()
        corpo = r.json()
        if isinstance(corpo, list):
            return corpo
        for k in ("posicoes", "data", "dados", "rows", "result", "historico"):
            if isinstance(corpo.get(k), list):
                return corpo[k]
        return []

    def _campo(self, p: dict, nome: str, padrao=None):
        for k in self.cfg["campos"][nome]:
            if p.get(k) not in (None, ""):
                return p[k]
        return padrao

    def _data(self, x):
        if x is None:
            return None
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00").replace(" ", "T"))
        return d if d.tzinfo else d.replace(tzinfo=self.fuso)

    def buscar(self, placa: str, dia: str) -> list[dict]:
        """Registros crus da API para uma placa num dia (AAAA-MM-DD, no fuso da API)."""
        return self._pedir(placa, dia)

    def normalizar(self, p: dict, v: Veiculo) -> Posicao | None:
        """Converte um registro cru da API numa Posicao; None se não tiver data GPS."""
        g = lambda k, dflt=None: self._campo(p, k, dflt)
        gps = self._data(g("gps_time"))
        if gps is None or g("lat") is None or g("lon") is None:
            return None
        srv = self._data(g("server_time")) or gps
        ign = g("ignition", False)
        return Posicao(
            gps_time=gps, server_time=srv, lat=float(g("lat")), lon=float(g("lon")),
            speed=float(g("speed", 0) or 0),
            ignition=str(ign).strip().lower() in ("1", "true", "sim", "ligada", "on"),
            satellites=int(float(g("satellites", 12) or 0)), hdop=float(g("hdop", 1) or 1),
            gsm_signal=int(float(g("gsm_signal", 5) or 0)),
            ext_voltage=float(g("ext_voltage", 27.6 if v.equipamento.sistema_tensao == 24 else 13.8) or 0),  # sem o campo, assume nominal
            battery_voltage=float(g("battery_voltage", 4.1) or 0),
            odometer=None if g("odometer") is None else float(g("odometer")),
            sensors={s.nome: p.get(s.nome) for s in v.equipamento.sensores},
        )

    def dias(self, inicio: datetime, fim: datetime) -> list[str]:
        out, d = [], inicio.astimezone(self.fuso).date()
        while d <= fim.astimezone(self.fuso).date():
            out.append(d.isoformat())
            d += timedelta(days=1)
        return out

    def posicoes(self, v: Veiculo, inicio: datetime, fim: datetime) -> list[Posicao]:
        out = []
        for dia in self.dias(inicio, fim):
            for p in self._pedir(v.placa, dia):
                pos = self.normalizar(p, v)
                if pos is not None and inicio <= pos.gps_time <= fim:
                    out.append(pos)
        return out


# ============================================================ Simulador
# Clientes fictícios: perfil de frota e propensão a falhas.
_PERFIS = [
    # nome, nível, cidade, tipo, frota, sensores, fator de falha, falha dominante
    ("Translog Oeste", "estrategico", "Chapecó", "caminhao", 380, "temp2", 0.8, None),
    ("Frio Sul Logística", "estrategico", "Concórdia", "caminhao", 260, "temp2", 1.6, "sensor"),
    ("Rodoviário Serra Azul", "padrao", "Lages", "caminhao", 210, None, 1.0, "buffer"),
    ("Laticínios Vale Verde", "estrategico", "Xanxerê", "caminhao", 175, "temp1", 1.2, "sensor"),
    ("Distribuidora Planalto", "padrao", "Passo Fundo", "carro", 160, None, 0.7, None),
    ("Agro Cargas Iguaçu", "padrao", "Cascavel", "caminhao", 150, "comb", 1.9, "offline"),
    ("TransBrasa Granéis", "estrategico", "Curitiba", "caminhao", 140, "comb", 1.0, "teleport"),
    ("Expresso Litoral", "padrao", "Itajaí", "caminhao", 120, None, 0.9, None),
    ("MotoEntrega Floripa", "basico", "Florianópolis", "moto", 110, None, 1.3, "gps"),
    ("Armazéns Uruguai", "padrao", "Erechim", "empilhadeira", 95, None, 1.1, "ignicao"),
    ("Cooperativa Alto Vale", "padrao", "Rio do Sul", "caminhao", 85, "temp1", 0.9, None),
    ("Bebidas Campos Gerais", "basico", "Ponta Grossa", "carro", 70, None, 0.8, "velocidade"),
    ("Transportes Morandini", "basico", "Joaçaba", "caminhao", 45, None, 2.2, "energia"),
    ("Mudanças Catarina", "basico", "Blumenau", "caminhao", 30, None, 0.6, None),
]

_CIDADES = {
    "Chapecó": (-27.10, -52.62), "Concórdia": (-27.23, -52.03), "Lages": (-27.82, -50.33),
    "Xanxerê": (-26.88, -52.40), "Passo Fundo": (-28.26, -52.41), "Cascavel": (-24.96, -53.46),
    "Curitiba": (-25.43, -49.27), "Itajaí": (-26.91, -48.66), "Florianópolis": (-27.60, -48.55),
    "Erechim": (-27.63, -52.27), "Rio do Sul": (-27.21, -49.64), "Ponta Grossa": (-25.09, -50.16),
    "Joaçaba": (-27.18, -51.50), "Blumenau": (-26.92, -49.07),
}

_MODELO = {"caminhao": ["FMC650", "FMC130", "FMB140"], "carro": ["FMC130", "FMB920"],
           "moto": ["FMC150"], "empilhadeira": ["FMC150", "FMC650"]}
_VEL = {"caminhao": (40, 95), "carro": (30, 110), "moto": (20, 70), "empilhadeira": (3, 15)}

# probabilidade base de cada falha por veículo (multiplicada pelo fator do cliente)
_FALHAS = {
    "offline": 0.035, "teleport": 0.025, "buffer_atual": 0.012, "buffer": 0.03,
    "perda_sinal": 0.03, "vel_invalida": 0.02, "vel_diverg": 0.015, "sensor": 0.06,
    "corte": 0.02, "tensao": 0.015, "bateria": 0.02, "gps": 0.025, "gps_congelado": 0.008,
    "gsm": 0.02, "ign_off": 0.012, "ign_const": 0.01, "odometro": 0.012,
}
_DOMINANTE = {
    "sensor": ["sensor"], "buffer": ["buffer", "buffer_atual"], "offline": ["offline", "corte"],
    "teleport": ["teleport", "gps"], "gps": ["gps", "gsm", "teleport"], "ignicao": ["ign_off", "ign_const"],
    "velocidade": ["vel_invalida", "vel_diverg"], "energia": ["corte", "tensao", "bateria", "offline"],
}


class SimulatedSource:
    """Gera uma base fictícia, mas com os defeitos reais de campo, para
    validar regras e telas antes de ligar na API."""

    def __init__(self, cfg: dict, agora: datetime):
        sc = cfg["simulado"]
        self.rng = random.Random(sc["semente"])
        self.agora = agora
        self.perfis = _PERFIS[: sc["clientes"]]
        self._clientes = [Cliente(id=f"C{i+1:03d}", nome=p[0], nivel=p[1], cidade=p[2])
                          for i, p in enumerate(self.perfis)]
        self._falhas: dict[str, set[str]] = {}
        self._veiculos = list(self._gerar_veiculos())

    def clientes(self):
        return self._clientes

    def veiculos(self):
        return iter(self._veiculos)

    # ------------------------------------------------ cadastro
    def _gerar_veiculos(self):
        rng = self.rng
        letras = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        for c, p in zip(self._clientes, self.perfis):
            _, _, cidade, tipo, frota, sensores, fator, dom = p
            for n in range(frota):
                placa = "".join(rng.choice(letras) for _ in range(3)) + str(rng.randint(0, 9)) + \
                    rng.choice(letras) + f"{rng.randint(0, 99):02d}"
                modelo = rng.choice(_MODELO[tipo])
                sens = []
                if sensores == "temp2":
                    sens = [Sensor("temp1", "temperatura"), Sensor("temp2", "temperatura")]
                elif sensores == "temp1":
                    sens = [Sensor("temp1", "temperatura")]
                elif sensores == "comb":
                    sens = [Sensor("combustivel", "combustivel")]
                vid = f"{c.id}-V{n+1:04d}"
                eq = Equipamento(id=str(350000000000000 + rng.randint(0, 99999999999)), modelo=modelo,
                                 firmware=rng.choice(["03.28.07", "03.29.01", "03.27.10"]),
                                 sistema_tensao=24 if tipo == "caminhao" else 12, sensores=sens)
                ativo = rng.random() > 0.05
                falhas = set()
                for f, prob in _FALHAS.items():
                    pr = prob * fator * (3.5 if dom and f in _DOMINANTE.get(dom, []) else 1)
                    if f == "sensor" and not sens:
                        continue
                    if rng.random() < pr:
                        falhas.add(f)
                self._falhas[vid] = falhas
                yield Veiculo(vid, placa, c.id, tipo, ativo, eq)

    # ------------------------------------------------ posições
    def posicoes(self, v: Veiculo, inicio: datetime, fim: datetime) -> list[Posicao]:
        rng = random.Random(zlib.crc32(v.id.encode()))
        falhas = self._falhas.get(v.id, set())
        cliente = next(c for c in self._clientes if c.id == v.cliente_id)
        lat, lon = _CIDADES[cliente.cidade]
        lat += rng.uniform(-0.3, 0.3)
        lon += rng.uniform(-0.3, 0.3)
        vmin, vmax = _VEL[v.tipo]
        tensao = 27.6 if v.equipamento.sistema_tensao == 24 else 13.8
        odo = rng.uniform(20000, 400000)
        heading = rng.uniform(0, 2 * math.pi)

        if not v.ativo and rng.random() < 0.6:
            return []

        # viagens do dia
        viagens, t = [], inicio + timedelta(hours=rng.uniform(0, 5))
        while t < fim:
            dur = timedelta(hours=rng.uniform(1, 4) if v.tipo != "empilhadeira" else rng.uniform(3, 8))
            viagens.append((t, min(t + dur, fim)))
            t = t + dur + timedelta(hours=rng.uniform(1, 5))

        def em_viagem(t):
            return any(a <= t < b for a, b in viagens)

        pts: list[Posicao] = []
        t = inicio
        temp_base = {s.nome: rng.uniform(-18, 4) for s in v.equipamento.sensores}
        comb = rng.uniform(30, 95)
        while t < fim:
            mov = em_viagem(t)
            passo = timedelta(minutes=2 if mov else 15)
            if mov:
                vel = rng.uniform(vmin, vmax)
                heading += rng.uniform(-0.25, 0.25)
                d = vel * passo.total_seconds() / 3600
                lat += d / 111 * math.cos(heading)
                lon += d / (111 * math.cos(math.radians(lat))) * math.sin(heading)
                odo += d
            else:
                vel = 0.0
            sensores = {}
            for s in v.equipamento.sensores:
                if s.tipo == "temperatura":
                    sensores[s.nome] = round(temp_base[s.nome] + rng.gauss(0, 0.6), 1)
                elif s.tipo == "combustivel":
                    comb = max(5, comb - (0.08 if mov else 0))
                    sensores[s.nome] = round(comb, 1)
            pts.append(Posicao(
                gps_time=t, server_time=t + timedelta(seconds=rng.uniform(2, 40)),
                lat=round(lat, 6), lon=round(lon, 6), speed=round(vel, 1), ignition=mov,
                satellites=rng.randint(8, 16), hdop=round(rng.uniform(0.6, 1.8), 1),
                gsm_signal=rng.randint(3, 5), ext_voltage=round(tensao + rng.gauss(0, 0.3) - (0 if mov else 1.2), 2),
                battery_voltage=round(rng.uniform(3.95, 4.15), 2), odometer=round(odo, 2), sensors=sensores,
            ))
            t += passo

        return self._injetar(v, pts, falhas, rng, fim)

    # ------------------------------------------------ defeitos
    def _injetar(self, v, pts, falhas, rng, fim):
        if not pts:
            return pts
        mov_idx = [i for i, p in enumerate(pts) if p.ignition]

        if "teleport" in falhas and len(pts) > 20:
            for _ in range(rng.randint(3, 15)):
                i = rng.randrange(1, len(pts) - 1)
                pts[i].lat += rng.choice([-1, 1]) * rng.uniform(0.5, 3.5)
                pts[i].lon += rng.choice([-1, 1]) * rng.uniform(0.5, 3.5)

        if "vel_invalida" in falhas and mov_idx:
            for i in rng.sample(mov_idx, min(len(mov_idx), rng.randint(2, 12))):
                pts[i].speed = rng.choice([rng.uniform(170, 255), 255.0])

        if "vel_diverg" in falhas:
            parados = [i for i, p in enumerate(pts) if not p.ignition][1:]
            for i in rng.sample(parados, min(len(parados), rng.randint(6, 15))):
                pts[i].speed = rng.uniform(20, 45)
                pts[i].lat, pts[i].lon = pts[i - 1].lat, pts[i - 1].lon

        if "sensor" in falhas and v.equipamento.sensores:
            s = rng.choice(v.equipamento.sensores).nome
            modo = rng.choice(["mudo", "erro", "erro", "congelado", "intermitente"])
            if modo == "mudo":
                for p in pts:
                    p.sensors.pop(s, None)
            elif modo == "erro":
                cod = rng.choice([-127, 85, 4095])
                for p in pts:
                    if rng.random() < 0.6:
                        p.sensors[s] = cod
            elif modo == "congelado":
                val = pts[0].sensors.get(s)
                for p in pts:
                    p.sensors[s] = val
            else:
                a = rng.randrange(0, max(1, len(pts) // 2))
                for p in pts[a: a + rng.randint(40, 90)]:
                    p.sensors.pop(s, None)

        if "corte" in falhas:
            for _ in range(rng.randint(2, 5)):
                a = rng.randrange(0, len(pts))
                for p in pts[a: a + rng.randint(1, 4)]:
                    p.ext_voltage = 0.0

        if "tensao" in falhas:
            baixo = 20.5 if v.equipamento.sistema_tensao == 24 else 10.2
            for p in pts:
                if p.ext_voltage >= 1:
                    p.ext_voltage = round(baixo + rng.gauss(0, 0.4), 2)

        if "bateria" in falhas:
            for p in pts[-rng.randint(5, 30):]:
                p.battery_voltage = round(rng.uniform(3.3, 3.55), 2)

        if "gps" in falhas:
            for p in pts:
                if rng.random() < 0.55:
                    p.satellites = rng.randint(0, 3)
                    p.hdop = round(rng.uniform(5.5, 20), 1)

        if "gps_congelado" in falhas and len(mov_idx) > 20:
            a = mov_idx[rng.randrange(0, len(mov_idx) - 15)]
            for i in range(a + 1, min(len(pts), a + 15)):
                if pts[i].ignition:
                    pts[i].lat, pts[i].lon = pts[a].lat, pts[a].lon

        if "gsm" in falhas:
            for p in pts:
                if rng.random() < 0.6:
                    p.gsm_signal = rng.randint(0, 1)

        if "ign_off" in falhas and mov_idx:
            a = rng.randrange(0, len(mov_idx))
            for i in mov_idx[a: a + 30]:
                pts[i].ignition = False

        if "ign_const" in falhas:
            for p in pts:
                p.ignition = True
                p.speed = 0.0
            base = pts[0]
            for p in pts:
                p.lat, p.lon, p.odometer = base.lat, base.lon, base.odometer

        if "odometro" in falhas and len(pts) > 10:
            i = rng.randrange(5, len(pts))
            salto = rng.choice([-rng.uniform(100, 5000), rng.uniform(200, 900)])
            for p in pts[i:]:
                p.odometer = round(p.odometer + salto, 2)

        if "perda_sinal" in falhas and len(mov_idx) > 30:
            remover = set()
            for _ in range(rng.randint(5, 12)):
                a = mov_idx[rng.randrange(0, len(mov_idx))]
                remover.update(range(a, a + rng.randint(9, 20)))
            pts = [p for i, p in enumerate(pts) if i not in remover or not p.ignition]

        if "buffer" in falhas:
            for p in pts:
                if rng.random() < 0.45:
                    p.server_time = p.gps_time + timedelta(minutes=rng.uniform(40, 240))

        if "buffer_atual" in falhas and len(pts) > 20:
            # bloco antigo despejado depois dos pontos novos -> último recebido é velho
            k = rng.randint(8, 20)
            bloco = pts[-(k + 40): -40] if len(pts) > k + 40 else pts[:k]
            chegada = pts[-1].server_time + timedelta(minutes=rng.uniform(1, 5))
            for j, p in enumerate(bloco):
                p.server_time = chegada + timedelta(seconds=j)

        if "offline" in falhas:
            corte = fim - timedelta(hours=rng.choice([rng.uniform(2.5, 6), rng.uniform(7, 23), rng.uniform(25, 40)]))
            causa = rng.choice(["energia", "gsm", "normal", "normal"])
            pts = [p for p in pts if p.server_time < corte]
            if pts and causa == "energia":
                pts[-1].ext_voltage = 0.0
            elif pts and causa == "gsm":
                pts[-1].gsm_signal = 1
        return pts
