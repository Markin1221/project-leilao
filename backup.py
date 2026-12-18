"""Backup do banco em arquivos de texto (JSONL) na pasta dados/, para guardar no GitHub.

Cada tabela vira dados/<tabela>.jsonl: uma linha por registro, sempre na mesma ordem.
As tabelas grandes sao divididas em partes (dados/lotes_leilao/2026-12.jsonl...), para nenhum
arquivo ficar enorme e as partes antigas quase nunca mudarem.
Assim o git so guarda o que mudou (o repositorio fica leve) e o banco pode ser
reconstruido do zero em qualquer lugar (outro PC, ou o site na Vercel).

Uso:
    python backup.py              exporta para dados/ e sobe para o GitHub (se configurado)
    python backup.py exportar     so exporta
    python backup.py restaurar    recria o leilao.db a partir de dados/ (o banco atual vira leilao.db.antigo)
"""
import json
import sqlite3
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
    "favoritos": "ln",
    "anotacoes": "ln, seq",
}


# tabelas divididas em partes: funcao que da o nome da parte de cada registro
PARTES = {
    "lotes_leilao": lambda r: (r["data_leilao"] or "sem-data")[:7],
    "lances_hist": lambda r: (r["ts"] or "sem-data")[:7],
    "fotos": lambda r: f"{(r['ln'] or 0) // 100000:03d}",
}


def _linha(row):
    return json.dumps(dict(row), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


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
    """Chamado pelo robo no fim de cada atualizacao."""
    from config import carregar
    exportar(log=log)
    if carregar().get("backup_github", True):
        subir(log=log)


# ---------------- restaurar ----------------
def restaurar(destino=None, log=print):
    """Cria um banco novo a partir de dados/*.jsonl."""
    import db
    destino = Path(destino or db.DB_PATH)
    if not (PASTA / "lotes_leilao").exists() and not (PASTA / "lotes_leilao.jsonl").exists():
        raise FileNotFoundError("Não achei o backup em dados/lotes_leilao/")
    tmp = destino.with_name(destino.name + ".novo")
    tmp.unlink(missing_ok=True)
    antes = db.DB_PATH
    db.DB_PATH = tmp
    try:
        db.iniciar()  # cria todas as tabelas e colunas
        con = sqlite3.connect(tmp)
        con.execute("PRAGMA foreign_keys = OFF")
        for arq in sorted(PASTA.glob("**/*.jsonl")):
            tab = arq.parent.name if arq.parent != PASTA else arq.stem
            cols_ok = {r[1] for r in con.execute(f"PRAGMA table_info({tab})")}
            if not cols_ok:
                continue
            n = 0
            nome = f"{tab}/{arq.stem}" if arq.parent != PASTA else tab
            with arq.open(encoding="utf-8") as f:
                for linha in f:
                    if not linha.strip():
                        continue
                    d = {k: v for k, v in json.loads(linha).items() if k in cols_ok}
                    con.execute(f"INSERT OR REPLACE INTO {tab} ({','.join(d)}) VALUES ({','.join('?' * len(d))})",
                                list(d.values()))
                    n += 1
            log(f"  {nome}: {n}")
        con.commit()
        con.close()
    finally:
        db.DB_PATH = antes
    if destino.exists():
        antigo = destino.with_name(destino.name + ".antigo")
        antigo.unlink(missing_ok=True)
        destino.rename(antigo)
        log(f"Banco anterior guardado como {antigo.name}")
    tmp.rename(destino)
    log(f"Banco recriado: {destino}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "salvar"
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if cmd == "exportar":
        exportar()
    elif cmd == "restaurar":
        restaurar()
    elif cmd == "salvar":
        salvar()
    else:
        print(__doc__)
