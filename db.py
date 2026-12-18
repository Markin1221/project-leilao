import os
import sqlite3
from pathlib import Path

# ONLINE: rodando na Vercel (ou ARREMATE_ONLINE=1). La o disco e so de leitura: o banco e montado
# em /tmp a partir do backup em dados/ (o que o robo sobe para o GitHub) e o site fica so para consulta.
ONLINE = bool(os.environ.get("VERCEL") or os.environ.get("ARREMATE_ONLINE"))
DB_PATH = Path("/tmp/leilao.db") if ONLINE else Path(__file__).parent / "leilao.db"
_montado = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS motos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    descricao TEXT NOT NULL,
    ano TEXT,
    placa TEXT,
    lote TEXT,
    categoria TEXT,
    data_compra TEXT,
    valor_arremate REAL DEFAULT 0,
    fipe REAL DEFAULT 0,
    revenda_alvo REAL DEFAULT 0,
    data_venda TEXT,
    valor_venda REAL,
    obs TEXT
);
CREATE TABLE IF NOT EXISTS gastos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    moto_id INTEGER NOT NULL REFERENCES motos(id) ON DELETE CASCADE,
    data TEXT,
    tipo TEXT,
    descricao TEXT,
    valor REAL NOT NULL
);
-- Lotes da Copart (todos os veiculos) (proximos leiloes + resultado)
CREATE TABLE IF NOT EXISTS lotes_leilao (
    ln INTEGER PRIMARY KEY,
    auction_id INTEGER,
    data_leilao TEXT,
    descricao TEXT, marca TEXT, modelo TEXT, versao TEXT,
    ano TEXT, ano_fab TEXT, km REAL,
    categoria TEXT, dano TEXT, condicao TEXT, local_fisico TEXT,
    valor_ref REAL, lance_atual REAL,
    vendedor TEXT, obs TEXT, foto TEXT,
    atualizado_em TEXT,
    valor_final REAL, status_final TEXT, bruto_final TEXT,
    alertado INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fotos (
    ln INTEGER, seq INTEGER, url_vga TEXT, url_hd TEXT, arquivo TEXT,
    PRIMARY KEY (ln, seq)
);
CREATE TABLE IF NOT EXISTS manutencoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    moto_id INTEGER NOT NULL REFERENCES motos(id) ON DELETE CASCADE,
    servico TEXT NOT NULL,
    data TEXT,
    km INTEGER,
    proxima_km INTEGER,      -- km da proxima troca (km + intervalo)
    proxima_data TEXT,       -- ou data limite (meses), o que vier primeiro
    valor REAL,
    gasto_id INTEGER,        -- gasto lancado junto, se teve valor
    obs TEXT
);
CREATE TABLE IF NOT EXISTS anotacoes (
    ln INTEGER, seq INTEGER, dados TEXT, atualizado_em TEXT,
    PRIMARY KEY (ln, seq)
);
CREATE TABLE IF NOT EXISTS favoritos (
    ln INTEGER PRIMARY KEY,
    criado_em TEXT,
    nota TEXT,
    ultimo_leilao TEXT,      -- data do ultimo leilao ja avisado
    ultima_verificacao TEXT,
    situacao TEXT,
    avisou_venda INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lances_hist (
    ln INTEGER, ts TEXT, lance REAL
);
CREATE TABLE IF NOT EXISTS precos_mercado (
    chave TEXT PRIMARY KEY, consulta TEXT, mediana REAL, n INTEGER,
    minimo REAL, maximo REAL, atualizado_em TEXT
);
CREATE TABLE IF NOT EXISTS fipe_cache (
    url TEXT PRIMARY KEY,
    resposta TEXT,
    salvo_em TEXT
);
"""


# campos completos do lote (adicionados em bancos antigos automaticamente)
COLUNAS_EXTRAS = [
    ("tipo_veiculo", "TEXT"), ("lote_no_leilao", "INTEGER"), ("chassi", "TEXT"), ("tipo_chassi", "TEXT"),
    ("tipo_documento", "TEXT"), ("blindado", "INTEGER"), ("chave", "TEXT"), ("final_placa", "TEXT"),
    ("combustivel", "TEXT"), ("cor", "TEXT"), ("motor", "TEXT"), ("comitente", "TEXT"), ("patio", "TEXT"),
    ("condicoes_url", "TEXT"), ("vendido", "INTEGER"), ("n_fotos", "INTEGER"),
    ("bruto_lista", "TEXT"), ("bruto_detalhe", "TEXT"), ("patio_leilao", "TEXT"),
]


# lotes da regiao (Vitoria): o que aparece nas telas e no modelo "so Vitoria"
SO_REGIAO = "COALESCE(fora_regiao, 0) = 0"


def conectar():
    global _montado
    if ONLINE and not _montado:
        _montado = True
        if not DB_PATH.exists():
            import backup
            backup.restaurar(DB_PATH, log=lambda *a: None)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def iniciar():
    with conectar() as con:
        cols = [r[1] for r in con.execute("PRAGMA table_info(lotes_leilao)")]
        if cols and "ln" not in cols:  # tabela antiga (vazia) da primeira versao
            con.execute("DROP TABLE lotes_leilao")
        con.executescript(SCHEMA)
        existentes = {r[1] for r in con.execute("PRAGMA table_info(lotes_leilao)")}
        for col, tipo in COLUNAS_EXTRAS:
            if col not in existentes:
                con.execute(f"ALTER TABLE lotes_leilao ADD COLUMN {col} {tipo}")
        if "fora_regiao" not in {r[1] for r in con.execute("PRAGMA table_info(lotes_leilao)")}:
            # 1 = lote de outro estado, gravado so para o modelo do Brasil todo
            con.execute("ALTER TABLE lotes_leilao ADD COLUMN fora_regiao INTEGER DEFAULT 0")
        if "km_atual" not in {r[1] for r in con.execute("PRAGMA table_info(motos)")}:
            con.execute("ALTER TABLE motos ADD COLUMN km_atual INTEGER")
        cols_m = {r[1] for r in con.execute("PRAGMA table_info(manutencoes)")}
        if "intervalo_km" not in cols_m:  # guarda o intervalo e os meses, para a edicao nao perder
            con.execute("ALTER TABLE manutencoes ADD COLUMN intervalo_km INTEGER")
            con.execute("ALTER TABLE manutencoes ADD COLUMN meses INTEGER")
            con.execute("""UPDATE manutencoes SET intervalo_km = proxima_km - km
                           WHERE proxima_km IS NOT NULL AND km IS NOT NULL""")
            con.execute("""UPDATE manutencoes SET meses =
                             (CAST(substr(proxima_data,1,4) AS INT) - CAST(substr(data,1,4) AS INT)) * 12
                             + CAST(substr(proxima_data,6,2) AS INT) - CAST(substr(data,6,2) AS INT)
                           WHERE proxima_data IS NOT NULL AND data IS NOT NULL""")
        # lotes gravados antes de salvar o tipo: o robo so pegava motos nessa epoca
        con.execute("""UPDATE lotes_leilao SET tipo_veiculo='Motos'
                       WHERE tipo_veiculo IS NULL AND data_leilao <= '2026-11-06'""")
        # ate dez/2026 so o patio de Vitoria era acompanhado
        con.execute("""UPDATE lotes_leilao SET patio_leilao='Vitória de Santo Antão - PE'
                       WHERE patio_leilao IS NULL AND auction_id IS NOT NULL""")
