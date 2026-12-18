"""Sincroniza o SQLite do PC (onde o robo grava) com o Postgres (Neon) que o site usa.

- Lotes, fotos, lances, FIPE e precos: o PC manda (so o que mudou desde a ultima vez).
- Compras, gastos, manutencoes, anotacoes e favoritos: o site (Postgres) e o dono; o PC
  recebe uma copia antes de cada rodada do robo (fica de backup no SQLite).
- Situacao dos favoritos (ultimo leilao avisado etc.): o robo atualiza e manda de volta.

Uso:  python sincronizar.py            manda o que mudou
      python sincronizar.py migrar     primeira vez: copia o leilao.db inteiro para o Postgres
"""
import json
import sys

import db
from db import conectar_local, conectar_pg, url_banco

PESSOAIS = ["usuarios", "motos", "gastos", "manutencoes", "anotacoes", "favoritos"]
LOTE = 1000


def configurado():
    return bool(url_banco(obrigatorio=False))


def _estado(con, chave, valor=None):
    con.execute("CREATE TABLE IF NOT EXISTS sync_estado (chave TEXT PRIMARY KEY, valor TEXT)")
    if valor is None:
        r = con.execute("SELECT valor FROM sync_estado WHERE chave=?", (chave,)).fetchone()
        return r[0] if r else None
    con.execute("INSERT OR REPLACE INTO sync_estado VALUES (?,?)", (chave, str(valor)))


def _dicts(rows):
    out = []
    for r in rows:
        d = dict(r)
        d.pop("alterado", None)
        out.append(d)
    return out


def enviar(log=print):
    """SQLite -> Postgres: o que o robo gravou."""
    if not configurado():
        log("Sincronização: sem DATABASE_URL (.env); o site não foi atualizado.")
        return False
    from backup import importar_linhas, guardar_kv
    db._iniciar_sqlite()
    db._iniciar_pg()
    loc = conectar_local()
    n_lotes = 0
    while True:  # lotes que mudaram, em partes
        rows = loc.execute("SELECT * FROM lotes_leilao WHERE alterado=1 LIMIT ?", (LOTE,)).fetchall()
        if not rows:
            break
        lns = [r["ln"] for r in rows]
        importar_linhas("lotes_leilao", _dicts(rows), log)
        marcas = ",".join("?" * len(lns))
        fotos = loc.execute(f"SELECT * FROM fotos WHERE ln IN ({marcas})", lns).fetchall()
        if fotos:
            importar_linhas("fotos", _dicts(fotos), log)
        loc.execute(f"UPDATE lotes_leilao SET alterado=0 WHERE ln IN ({marcas})", lns)
        loc.commit()
        n_lotes += len(lns)
    # lances novos (pelo rowid)
    ult = int(_estado(loc, "lances_rowid") or 0)
    novos = loc.execute("SELECT rowid AS rid, ln, ts, lance FROM lances_hist WHERE rowid>? ORDER BY rowid",
                        (ult,)).fetchall()
    if novos:
        importar_linhas("lances_hist", [{"ln": r["ln"], "ts": r["ts"], "lance": r["lance"]} for r in novos], log)
        _estado(loc, "lances_rowid", novos[-1]["rid"])
        loc.commit()
    for tab in ("precos_mercado", "fipe_cache"):  # pequenas: vai tudo
        rows = loc.execute(f"SELECT * FROM {tab}").fetchall()
        if rows:
            importar_linhas(tab, _dicts(rows), log)
    # situacao dos favoritos (quem cria e apaga favorito e o site; o robo so atualiza a situacao)
    favs = loc.execute("""SELECT ln, ultimo_leilao, ultima_verificacao, situacao, avisou_venda, usuario_id
                          FROM favoritos""").fetchall()
    if favs:
        with conectar_pg() as pg:
            for f in favs:
                pg.execute("""UPDATE favoritos SET ultimo_leilao=?, ultima_verificacao=?, situacao=?, avisou_venda=?
                              WHERE ln=? AND usuario_id=?""", (f[1], f[2], f[3], f[4], f[0], f[5]))
    loc.close()
    try:
        from config import carregar
        guardar_kv("config", json.dumps(carregar(), ensure_ascii=False))
    except Exception as e:
        log(f"Sincronização: config não foi ({e})")
    log(f"Sincronização: {n_lotes} lote(s) e {len(novos)} lance(s) enviados para o site.")
    return True


def receber(log=print):
    """Postgres -> SQLite: seus dados (feitos no site) e lotes importados pelo site, antes do robo rodar."""
    if not configurado():
        return False
    db._iniciar_sqlite()
    db._iniciar_pg()
    loc = conectar_local()
    pg = conectar_pg()
    vazio = pg.execute("SELECT COUNT(*) FROM motos").fetchone()[0] == 0 and \
        pg.execute("SELECT COUNT(*) FROM favoritos").fetchone()[0] == 0
    tem_local = loc.execute("SELECT (SELECT COUNT(*) FROM motos) + (SELECT COUNT(*) FROM favoritos)").fetchone()[0]
    if vazio and tem_local:
        # primeira vez: o Postgres ainda nao tem seus dados; manda os do PC em vez de apagar
        from backup import importar_linhas
        for tab in PESSOAIS:
            rows = loc.execute(f"SELECT * FROM {tab}").fetchall()
            if tab == "usuarios":
                rows = [r for r in rows if r["id"] != 1]  # o adm ja existe nos dois
            if rows:
                importar_linhas(tab, _dicts(rows), log)
        log("Sincronização: seus dados do PC foram copiados para o site.")
    else:
        loc.execute("PRAGMA foreign_keys = OFF")
        for tab in PESSOAIS:  # copia fiel do site
            rows = pg.execute(f"SELECT * FROM {tab}").fetchall()
            cols_loc = {r[1] for r in loc.execute(f"PRAGMA table_info({tab})")}
            loc.execute(f"DELETE FROM {tab}")
            for r in rows:
                d = {k: r[k] for k in r.keys() if k in cols_loc}
                loc.execute(f"INSERT INTO {tab} ({','.join(d)}) VALUES ({','.join('?' * len(d))})", list(d.values()))
        loc.execute("PRAGMA foreign_keys = ON")
    # lotes que entraram pelo site/app (importados) e o robo ainda nao tem
    locais = {r[0] for r in loc.execute("SELECT ln FROM lotes_leilao")}
    faltam = [r for r in pg.execute("SELECT * FROM lotes_leilao").fetchall() if r["ln"] not in locais] \
        if pg.execute("SELECT COUNT(*) FROM lotes_leilao").fetchone()[0] > len(locais) else []
    if faltam:
        cols_loc = {r[1] for r in loc.execute("PRAGMA table_info(lotes_leilao)")}
        for r in faltam:
            d = {k: r[k] for k in r.keys() if k in cols_loc}
            d["alterado"] = 0
            loc.execute(f"INSERT OR IGNORE INTO lotes_leilao ({','.join(d)}) VALUES ({','.join('?' * len(d))})",
                        list(d.values()))
        loc.execute(f"UPDATE lotes_leilao SET alterado=0 WHERE ln IN ({','.join('?' * len(faltam))})",
                    [r["ln"] for r in faltam])
    pg.commit()
    loc.commit()
    loc.close()
    log(f"Sincronização: dados do site copiados para o PC ({len(faltam)} lote(s) novo(s) do site).")
    return True


def migrar(log=print):
    """Primeira vez: tudo do leilao.db para o Postgres."""
    from backup import migrar as copiar, guardar_kv
    copiar(log=log)
    loc = conectar_local()
    db._iniciar_sqlite()
    loc.execute("UPDATE lotes_leilao SET alterado=0")
    r = loc.execute("SELECT MAX(rowid) FROM lances_hist").fetchone()[0]
    _estado(loc, "lances_rowid", r or 0)
    loc.commit()
    loc.close()
    prev = db.RAIZ / "dados" / "previsoes.json"
    if prev.exists():
        guardar_kv("previsoes", prev.read_text(encoding="utf-8"))
    try:
        from config import carregar
        guardar_kv("config", json.dumps(carregar(), ensure_ascii=False))
    except Exception:
        pass


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    db.usar_local()
    if len(sys.argv) > 1 and sys.argv[1] == "migrar":
        migrar()
    else:
        receber()
        enviar()
