"""Configuracao em config.json (criado na primeira execucao)."""
import json
from pathlib import Path

ARQ = Path(__file__).parent / "config.json"

PADRAO = {
    # backup: no fim de cada atualizacao do robo, exporta o banco para dados/ e sobe para o GitHub
    "backup_github": True,
    "backup_pessoal": False,        # true = inclui compras, gastos, manutencoes e favoritos (so com repositorio PRIVADO)
    # leiloes do Brasil todo: grava (sem fotos e sem ficha completa) os lotes desses tipos guardados em outros estados
    "brasil_todo": True,
    "brasil_tipos": ["Motos"],
    "modelo_escopo": "vitoria",     # modelo usado nas previsoes: "vitoria" ou "brasil"
    "patio": 92,                    # patio principal (ao vivo): Vitoria de Santo Antao - PE
    "patios": [92],                 # leiloes gravados inteiros (todos os lotes)
    # de leiloes de OUTROS patios, grava so os veiculos guardados aqui (local fisico contem o texto)
    "local_fisico": "VITÓRIA DE SANTO ANTÃO",
    "comissao_pct": 5,
    "taxas_padrao": 500,            # CHUTE: taxa adm/patio da Copart (confira no edital)
    "documentacao_padrao": 600,     # CHUTE: transferencia + vistoria + laudo
    "frete_local": 150,             # CHUTE: buscar no patio de Vitoria
    "frete_outro_patio": 900,       # CHUTE: moto fisicamente em outro patio (ex.: Eusebio-CE)
    "margem_alvo": 20,
    # revenda = valor de referencia (FIPE) x fator. Venda rapida fica abaixo da FIPE.
    "fator_revenda": {"financiamento": 0.90, "roubo": 0.85, "pequena": 0.80, "media": 0.65, "sucata": 0},
    # quando tem anuncio na OLX-PE: revenda = mediana dos anuncios x fator
    # (anuncio e preco pedido; a venda sai abaixo, e sinistro vende bem pior)
    "fator_sobre_anuncio": {"financiamento": 0.93, "roubo": 0.88, "pequena": 0.82, "media": 0.68, "sucata": 0},
    # manutencao esperada antes de vender (revisao, pneus, relacao, bateria, pecas)
    "manutencao_padrao": {"financiamento": 800, "roubo": 1200, "pequena": 1500, "media": 3500, "sucata": 0},
    "reserva_pct": 10,               # imprevistos, sobre o custo total
    "pessimista_venda_pct": 10,      # cenario ruim: vende 10% mais barato...
    "pessimista_manutencao_x": 2,    # ...e a manutencao sai o dobro
    "navegador_visivel": False,     # mude para true se a Copart bloquear o robo
    "pesquisar_olx": False,         # a OLX bloqueia robos (Cloudflare); desligado
    "baixar_fotos": True,           # baixa as fotos (tamanho medio) pra pasta fotos/; False usa direto da Copart
    # carro: manutencao padrao = a da moto x este fator
    "manutencao_carro_x": 4,
    "central_url": "",              # Central de Notificacoes: endereco do servidor (https://...)
    "central_token": "",            # token do bot dos favoritos
    "telegram_token": "",
    "telegram_chat_id": "",
    "interesses": [
        {"tipo": "Motos", "modelo": "CG 160", "ano_min": 2020, "lance_ate": 12000},
    ],
}


def salvar(alteracoes):
    """Grava chaves no config.json sem mexer no resto."""
    dados = json.loads(ARQ.read_text(encoding="utf-8")) if ARQ.exists() else dict(PADRAO)
    dados.update(alteracoes)
    ARQ.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def carregar():
    if not ARQ.exists():
        try:
            ARQ.write_text(json.dumps(PADRAO, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:  # site online: disco so de leitura
            pass
    dados = json.loads(ARQ.read_text(encoding="utf-8")) if ARQ.exists() else {}
    cfg = {**PADRAO, **dados}
    for k in ("fator_revenda", "fator_sobre_anuncio", "manutencao_padrao"):  # mantem chaves novas mesmo com config antigo
        cfg[k] = {**PADRAO[k], **dados.get(k, {})}
    if not cfg.get("patios"):
        cfg["patios"] = [cfg["patio"]]
    return cfg
