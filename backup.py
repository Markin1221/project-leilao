"""Backup do banco em arquivos de texto (JSONL) na pasta dados/, para guardar no GitHub.

Cada tabela vira dados/<tabela>.jsonl: uma linha por registro, sempre na mesma ordem.
As tabelas grandes sao divididas em partes (dados/lotes_leilao/2026-12.jsonl...), para nenhum
arquivo ficar enorme e as partes antigas quase nunca mudarem.
Assim o git so guarda o que mudou (o repositorio fica leve) e o banco pode ser
reconstruido do zero em qualquer lugar (outro PC, ou o site na Vercel).

Uso:
    python backup.py              exporta para dados/ e sobe para o GitHub (se configurado)
    python backup.py exportar     so exporta
    python backup.py restaurar    devolve para o banco (Postgres) tudo o que esta em dados/ (junta, nao apaga nada)
    python backup.py migrar [arquivo.db]   copia um banco SQLite antigo (leilao.db) para o Postgres
"""
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).parent
PASTA = RAIZ / "dados"

# dados dos leiloes (publicos, vem da Copart)
TABELAS_LOTES = {
    "lotes_leilao": "ln",
    "fotos": "ln, seq",
    "lances_hist": "ln, ts, lance",
    "precos_mercado": "chave",
    "fipe_cache": "url",
}
# seus dados (compras, gastos...): so vao para o GitHub com "backup_pessoal": true no config.json
TABELAS_PESSOAIS = {
    "motos": "id",
    "gastos": "id",
    "manutencoes": "id",
    "favoritos": "usuario_id, ln",
    "anotacoes": "usuario_id, ln, seq",
}


# tabelas divididas em partes: funcao que da o nome da parte de cada registro
PARTES = {
    "lotes_leilao": lambda r: (r["data_leilao"] or "sem-data")[:7],
    "lances_hist": lambda r: (r["ts"] or "sem-data")[:7],
    "fotos": lambda r: f"{(r['ln'] or 0) // 100000:03d}",
}


def _linha(row):
    d = dict(row)
    d.pop("alterado", None)  # controle da sincronizacao, nao e dado
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _gravar(arq, linhas):
    """Grava so se mudou (nao mexe na data do arquivo a toa). Devolve True se mudou."""
    texto = "\n".join(linhas) + ("\n" if linhas else "")
    if arq.exists() and arq.read_text(encoding="utf-8") == texto:
        return False
    arq.write_text(texto, encoding="utf-8", newline="\n")
    return True


def exportar(pessoal=None, log=print):
    from config import carregar
    from db import conectar
    cfg = carregar()
    pessoal = cfg.get("backup_pessoal", False) if pessoal is None else pessoal
    tabelas = dict(TABELAS_LOTES, **(TABELAS_PESSOAIS if pessoal else {}))
    PASTA.mkdir(exist_ok=True)
    mudou, total = [], 0
    with conectar() as con:
        existentes = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for tab, ordem in tabelas.items():
            if tab not in existentes:
                continue
            rows = con.execute(f"SELECT * FROM {tab} ORDER BY {ordem}").fetchall()
            total += len(rows)
            if tab in PARTES:
                partes = {}
                for r in rows:
                    partes.setdefault(PARTES[tab](r), []).append(_linha(r))
                pasta = PASTA / tab
                pasta.mkdir(exist_ok=True)
                alterou = False
                for nome, linhas in partes.items():
                    alterou |= _gravar(pasta / f"{nome}.jsonl", linhas)
                for velho in pasta.glob("*.jsonl"):  # parte que ficou vazia
                    if velho.stem not in partes:
                        velho.unlink()
                        alterou = True
                if alterou:
                    mudou.append(tab)
            elif _gravar(PASTA / f"{tab}.jsonl", [_linha(r) for r in rows]):
                mudou.append(tab)
    if not pessoal:  # nao deixa copia velha de dados pessoais para tras
        for tab in TABELAS_PESSOAIS:
            (PASTA / f"{tab}.jsonl").unlink(missing_ok=True)
    if _exportar_previsoes(log):
        mudou.append("previsoes")
    log(f"Backup: {total} registros em dados/ ({', '.join(mudou) or 'nada mudou'})")
    return mudou


def _exportar_previsoes(log=print):
    """Previsoes do modelo prontas (o site online nao roda o modelo: so le este arquivo)."""
    try:
        import modelo
        if not modelo.disponivel():
            return False
        from db import conectar
        with conectar() as con:
            lotes = con.execute("SELECT * FROM lotes_leilao WHERE valor_ref > 0").fetchall()
        saida = {"gerado_em": datetime.now().isoformat(timespec="seconds"), "escopo": modelo.escopo_ativo(),
                 "metricas": {e: modelo.metricas(e) for e in modelo.ESCOPOS}, "lotes": {}}
        preds = modelo.prever(lotes)
        for l in lotes:
            p = preds.get(l["ln"])
            if p:
                saida["lotes"][str(l["ln"])] = {"p": [round(x, 5) for x in p[:3]], "cego": bool(p[3]),
                                                "certeza": modelo.certeza(l)}
        texto = json.dumps(saida, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        arq = PASTA / "previsoes.json"
        guardar_kv("previsoes", texto)  # o site le daqui
        antigo = arq.read_text(encoding="utf-8") if arq.exists() else ""
        # ignora a data de geracao ao comparar
        if antigo and json.loads(antigo).get("lotes") == json.loads(texto)["lotes"] \
                and json.loads(antigo).get("metricas") == saida["metricas"]:
            return False
        arq.write_text(texto, encoding="utf-8")
        return True
    except Exception as e:
        log(f"Backup: previsões não exportadas ({e})")
        return False


def _git(*args):
    return subprocess.run(["git", *args], cwd=RAIZ, capture_output=True, text=True, timeout=300)


def subir(log=print):
    """git add dados/ + commit + push. Precisa do git instalado e do repositorio ja ligado ao GitHub."""
    try:
        if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
            log("Backup: esta pasta não é um repositório git; o backup ficou só em dados/.")
            return False
    except FileNotFoundError:
        log("Backup: git não instalado; o backup ficou só em dados/.")
        return False
    _git("add", "-A", "dados")
    if _git("diff", "--cached", "--quiet", "--", "dados").returncode == 0:
        log("Backup: nada novo para subir.")
        return True
    r = _git("commit", "-m", f"backup dos dados {datetime.now():%d/%m/%Y %H:%M}", "--", "dados")
    if r.returncode != 0:
        log(f"Backup: commit falhou: {(r.stderr or r.stdout).strip()[:300]}")
        return False
    r = _git("push")
    if r.returncode != 0:
        # outro PC (ou voce) subiu antes: junta e tenta de novo
        _git("pull", "--rebase", "--autostash")
        r = _git("push")
    if r.returncode != 0:
        log(f"Backup: push falhou (fica no commit local e sobe na próxima): {(r.stderr or r.stdout).strip()[:300]}")
        return False
    log("Backup: enviado para o GitHub.")
    return True


def salvar(log=print):
    """Chamado pelo robo no fim de cada atualizacao: manda o SQLite para o Postgres (site)
    e guarda a copia em texto em dados/ no GitHub."""
    from config import carregar
    import sincronizar
    sincronizar.enviar(log=log)
    exportar(log=log)
    if carregar().get("backup_github", True):
        subir(log=log)


# ---------------- valores soltos no banco (para o site online) ----------------
def guardar_kv(chave, valor):
    """Guarda no Postgres (se configurado): e de la que o site le."""
    from db import conectar_pg, url_banco, ONLINE
    if not (ONLINE or url_banco(obrigatorio=False)):
        return
    with conectar_pg() as con:
        con.execute("""INSERT INTO kv (chave, valor, atualizado_em) VALUES (?,?,?) ON CONFLICT (chave)
                       DO UPDATE SET valor=excluded.valor, atualizado_em=excluded.atualizado_em""",
                    (chave, valor, datetime.now().isoformat(timespec="seconds")))


def ler_kv(chave):
    from db import conectar_pg
    try:
        with conectar_pg() as con:
            r = con.execute("SELECT valor FROM kv WHERE chave=?", (chave,)).fetchone()
        return r[0] if r else None
    except Exception:
        return None


# ---------------- importar (restaurar backup / migrar do SQLite) ----------------
CHAVES = dict(TABELAS_LOTES, **TABELAS_PESSOAIS, usuarios="id")  # usuarios nunca vai para o GitHub
COM_ID = ("motos", "gastos", "manutencoes", "usuarios")


def _tipos(con, tab):
    return {r[0]: r[1] for r in con.execute(
        """SELECT column_name, data_type FROM information_schema.columns
           WHERE table_name=? AND table_schema=current_schema()""", (tab,))}


def _converter(v, tipo):
    """Acerta o tipo (o SQLite aceitava qualquer coisa em qualquer coluna)."""
    if v is None or v == "" and tipo != "text":
        return None
    try:
        if tipo == "text":
            return v if isinstance(v, str) else str(v)
        if tipo in ("bigint", "integer", "smallint"):
            return int(float(v))
        if tipo in ("double precision", "real", "numeric"):
            return float(v)
    except (TypeError, ValueError):
        return None
    return v


def importar_linhas(tab, linhas, log=print, lote=2000):
    """Grava uma lista de dicts na tabela do POSTGRES (insere ou atualiza pela chave). Devolve quantas."""
    from db import conectar_pg
    con = conectar_pg()
    tipos = _tipos(con, tab)
    if not tipos:
        log(f"  {tab}: tabela não existe no banco, pulando")
        return 0
    chave = CHAVES[tab]
    total = 0
    for i in range(0, len(linhas), lote):
        parte = linhas[i:i + lote]
        cols = [c for c in tipos if any(c in d for d in parte)]
        dados = [tuple(_converter(d.get(c), tipos[c]) for c in cols) for d in parte]
        atualiza = [c for c in cols if c not in [k.strip() for k in chave.split(",")]]
        sql = (f"INSERT INTO {tab} ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))}) "
               f"ON CONFLICT ({chave}) " + (f"DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in atualiza)}"
                                             if atualiza else "DO NOTHING"))
        with con.raw.cursor() as cur:
            cur.executemany(sql, dados)
        con.commit()
        total += len(parte)
    if tab in COM_ID:  # o proximo id continua depois do maior que veio
        with conectar_pg() as c2:
            c2.execute(f"SELECT setval(pg_get_serial_sequence('{tab}', 'id'), GREATEST((SELECT MAX(id) FROM {tab}), 1))")
    return total


def _ordem_tabelas(nomes):
    # pais antes dos filhos (gastos e manutencoes apontam para motos)
    return sorted(nomes, key=lambda t: ({"usuarios": 0, "motos": 1, "lotes_leilao": 1}.get(t, 2), t))


def restaurar(log=print):
    """Junta no banco tudo o que esta em dados/ (insere o que falta, atualiza o que mudou)."""
    from db import _iniciar_pg
    _iniciar_pg()
    if not PASTA.exists():
        raise FileNotFoundError("Não achei a pasta dados/")
    por_tab = {}
    for arq in sorted(PASTA.glob("**/*.jsonl")):
        tab = arq.parent.name if arq.parent != PASTA else arq.stem
        if tab in CHAVES:
            por_tab.setdefault(tab, []).append(arq)
    for tab in _ordem_tabelas(por_tab):
        linhas = []
        for arq in por_tab[tab]:
            with arq.open(encoding="utf-8") as f:
                linhas += [json.loads(x) for x in f if x.strip()]
        log(f"  {tab}: {importar_linhas(tab, linhas, log)}")
    prev = PASTA / "previsoes.json"
    if prev.exists():
        guardar_kv("previsoes", prev.read_text(encoding="utf-8"))
    log("Backup devolvido para o banco.")


def migrar(arquivo=None, log=print):
    """Copia um banco SQLite (o leilao.db antigo) inteiro para o Postgres."""
    import sqlite3
    from db import _iniciar_pg
    arquivo = Path(arquivo or RAIZ / "leilao.db")
    if not arquivo.exists():
        raise FileNotFoundError(f"Não achei {arquivo}")
    _iniciar_pg()
    src = sqlite3.connect(f"file:{arquivo}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    existentes = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for tab in _ordem_tabelas([t for t in CHAVES if t in existentes]):
        linhas = [dict(r) for r in src.execute(f"SELECT * FROM {tab}")]
        if tab == "usuarios":  # o Postgres ja cria o adm; as contas do SQLite completam
            linhas = [l for l in linhas if l.get("id") != 1]
        log(f"  {tab}: {importar_linhas(tab, linhas, log)} de {len(linhas)}")
    src.close()
    log("Migração concluída.")


def sincronizar_config():
    """Manda o config.json do PC para o banco, para o site online usar os mesmos custos e ajustes."""
    from config import carregar
    guardar_kv("config", json.dumps(carregar(), ensure_ascii=False))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "salvar"
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    import db
    db.usar_local()  # o backup sai do SQLite do PC
    if cmd == "exportar":
        exportar()
    elif cmd == "restaurar":
        restaurar()
    elif cmd == "migrar":
        migrar(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "salvar":
        salvar()
    else:
        print(__doc__)
