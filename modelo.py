"""Modelo de previsao do valor de arremate (em % da FIPE).

Alvo: valor_final / valor_ref (FIPE). Prever a % e multiplicar pela FIPE generaliza
melhor que prever o valor em reais (carros de R$ 15 mil e de R$ 150 mil no mesmo modelo).
Usa gradient boosting com variaveis categoricas nativas; a faixa vem dos erros da validacao cruzada.
"""
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

from db import conectar, SO_REGIAO

PASTA = Path(__file__).parent / "modelo"
# dois modelos: so com os lotes da Vitoria, e com o Brasil todo (incluindo a Vitoria)
ESCOPOS = {"vitoria": "Só Vitória", "brasil": "Brasil todo"}


def _arq(escopo, tipo):
    """modelo/modelo_vitoria.joblib, modelo/metricas_brasil.json..."""
    antigo = PASTA / ("modelo.joblib" if tipo == "joblib" else "metricas.json")
    novo = PASTA / (f"modelo_{escopo}.joblib" if tipo == "joblib" else f"metricas_{escopo}.json")
    if escopo == "vitoria" and antigo.exists() and not novo.exists():
        antigo.rename(novo)  # o modelo antigo so tinha lotes da Vitoria
    return novo


def escopo_ativo():
    from config import carregar
    e = carregar().get("modelo_escopo") or "vitoria"
    return e if e in ESCOPOS else "vitoria"


CATEGORICAS = ["tipo_veiculo", "categoria", "dano", "condicao", "combustivel", "tipo_documento",
               "marca", "comitente", "tipo_chassi", "patio_leilao", "uf"]
NUMERICAS = ["idade", "log_fipe", "fora_patio", "tem_chave", "lance_pre"]

# metas de quantidade de vendidos (com preco) para treinar
META_MINIMA = 300      # primeiro modelo util: ja bate a media por categoria
META_BOA = 1000        # modelo estavel, com segmentos (motos, picapes, SUVs) bem representados
META_SEGMENTO = 300    # para um modelo so de um tipo (ex.: so motos)

NOMES = {"tipo_veiculo": "Tipo", "categoria": "Condição do lote", "dano": "Monta", "condicao": "Funcionamento",
         "combustivel": "Combustível", "tipo_documento": "Documento", "marca": "Marca", "comitente": "Comitente",
         "tipo_chassi": "Chassi", "idade": "Idade", "log_fipe": "Valor FIPE", "fora_patio": "Fora do pátio",
         "tem_chave": "Tem chave", "patio_leilao": "Pátio do leilão", "uf": "Estado do veículo", "lance_pre": "Lance antes do leilão"}


_prontas = {}


def prontas():
    """Previsoes ja calculadas no PC (dados/previsoes.json). O site online usa isto, sem rodar o modelo."""
    import time
    if "d" not in _prontas or time.time() - _prontas.get("t", 0) > 300:
        _prontas["t"] = time.time()
        texto = None
        try:
            from db import usa_postgres
            if usa_postgres():
                from backup import ler_kv
                texto = ler_kv("previsoes")
        except Exception:
            texto = None
        try:
            texto = texto or (Path(__file__).parent / "dados" / "previsoes.json").read_text(encoding="utf-8")
            _prontas["d"] = json.loads(texto)
        except (OSError, ValueError):
            _prontas["d"] = None
    return _prontas["d"]


def disponivel():
    try:
        import sklearn  # noqa: F401
        import pandas  # noqa: F401
        return True
    except ImportError:
        return False


def _norm(v):
    import unicodedata
    s = str(v or "?").strip().upper()
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)) or "?"


def _lance_lista(s):
    try:
        return float(json.loads(s).get("hb") or 0)
    except (TypeError, ValueError, AttributeError):
        return float("nan")


def _features(df, treino=False):
    import numpy as np
    import pandas as pd
    df = df.copy()
    df["uf"] = df["local_fisico"].fillna("").str.split(" - ").str[-1].str.strip()
    X = pd.DataFrame(index=df.index)
    for col in CATEGORICAS:
        X[col] = df[col].map(_norm).astype("category")
    ano = pd.to_numeric(df["ano"], errors="coerce")
    X["idade"] = date.today().year - ano
    X["log_fipe"] = np.log(df["valor_ref"].clip(lower=1000))
    # veiculo guardado em outro patio que nao o do leilao (frete pesa no lance)
    fis = df["local_fisico"].map(_norm).str.split(" - ").str[0]
    lei = df["patio_leilao"].fillna("Vitória de Santo Antão - PE").map(_norm).str.split(" - ").str[0]
    X["fora_patio"] = (fis != lei).astype(int)
    X["tem_chave"] = (df["chave"].fillna("") == "Sim").astype(int)
    # lance que ja existe antes do leilao (pre-lances no site), em % da FIPE.
    # No treino so vale o lance gravado ANTES do dia do leilao (senao seria o proprio resultado);
    # na previsao, o lance atual.
    if treino:
        hb = df["bruto_lista"].map(_lance_lista)
        antes = df["atualizado_em"].fillna("").str[:10] < df["data_leilao"].fillna("")
        lance = hb.where(antes)
    else:
        lance = pd.to_numeric(df["lance_atual"], errors="coerce")
    X["lance_pre"] = lance / df["valor_ref"].clip(lower=1)
    return X


def _dados_treino(escopo="vitoria"):
    import pandas as pd
    filtro = f" AND {SO_REGIAO}" if escopo == "vitoria" else ""
    with conectar() as con:
        rows = con.execute("SELECT * FROM lotes_leilao WHERE vendido=1 AND valor_final>0 AND valor_ref>0" + filtro).fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    df["fora_regiao"] = df["fora_regiao"].fillna(0).astype(int)
    df["pct"] = df["valor_final"] / df["valor_ref"]
    # tira valores claramente errados (lance simbolico, erro de cadastro)
    return df[(df["pct"] > 0.03) & (df["pct"] < 1.2)].copy()


def _novo():
    from sklearn.ensemble import HistGradientBoostingRegressor
    return HistGradientBoostingRegressor(loss="absolute_error", categorical_features="from_dtype", max_iter=300,
                                         learning_rate=0.05, min_samples_leaf=20, max_depth=4, random_state=0)


# ---------------- acompanhamento do treino ----------------
import threading
import time as _time

_trava_treino = threading.Lock()
PROGRESSO = {"rodando": False, "fila": [], "escopo": None, "etapa": "", "feito": 0, "total": 1,
             "inicio": None, "fim": None, "log": [], "erro": None, "resultados": {}}


def _passo(etapa=None, avancar=0, msg=None):
    p = PROGRESSO
    if etapa:
        p["etapa"] = etapa
    p["feito"] = min(p["feito"] + avancar, p["total"])
    if msg:
        p["log"].append({"t": round(_time.time() - (p["inicio"] or _time.time()), 1), "msg": msg})
        p["log"] = p["log"][-60:]


def iniciar_treino(escopos):
    """Treina em segundo plano (a pagina acompanha por /api/modelo/progresso). False se ja esta rodando."""
    if not _trava_treino.acquire(blocking=False):
        return False
    P = PROGRESSO
    P.update(rodando=True, fila=list(escopos), escopo=None, etapa="Começando", feito=0,
             total=PASSOS * len(escopos), inicio=_time.time(), fim=None, log=[], erro=None, resultados={})

    def rodar():
        erros = []
        try:
            for e in escopos:
                P["escopo"] = e
                _passo(msg=f"— {ESCOPOS[e]} —")
                base = P["feito"]
                try:
                    met = treinar(e, _passo)
                    P["resultados"][e] = {"mae": met["mae_pct"], "n": met["n"]}
                    _passo(msg=f"{ESCOPOS[e]}: pronto. Erro médio {met['mae_pct'] * 100:.1f} pts com {met['n']} vendidos.")
                except Exception as ex:
                    erros.append(str(ex))
                    _passo(msg=f"Erro: {ex}")
                P["feito"] = base + PASSOS
            if P["resultados"]:
                try:  # previsoes novas para o site online
                    import backup
                    backup._exportar_previsoes(log=lambda m: _passo(msg=m))
                    _passo(msg="Previsões enviadas para o site.")
                except Exception as ex:
                    _passo(msg=f"Previsões não foram para o site: {ex}")
        finally:
            P.update(rodando=False, fim=_time.time(), etapa="Concluído" if not erros else "Terminou com erro",
                     erro=" ".join(erros) or None)
            _trava_treino.release()

    threading.Thread(target=rodar, daemon=True).start()
    return True


PASSOS = 5 + 30 + 1 + 4 + 1  # validacao (5 dobras) + curva (6 tamanhos x 5) + modelo final + importancias + salvar


def treinar(escopo="vitoria", passo=None):
    """Treina, avalia com validacao cruzada e salva. Devolve as metricas.
    passo(etapa, avancar, msg): chamado a cada etapa, para acompanhar o progresso."""
    import joblib
    import numpy as np
    from sklearn.inspection import permutation_importance
    from sklearn.model_selection import KFold

    passo = passo or (lambda *a, **k: None)
    passo("Lendo os lotes vendidos")
    df = _dados_treino(escopo)
    n = len(df)
    if n < 80:
        raise ValueError(f"{ESCOPOS[escopo]}: só {n} vendidos com preço. Precisa de pelo menos 80 para treinar.")
    passo(msg=f"{n} vendidos com preço ({int((df['fora_regiao'] == 1).sum())} de outros estados)")
    X, y = _features(df, treino=True), df["pct"].values
    dobras = list(KFold(5, shuffle=True, random_state=0).split(X))

    # validacao cruzada: cada lote e previsto por um modelo que nao o viu
    pred = np.zeros(n)
    for i, (tr, te) in enumerate(dobras, 1):
        passo(f"Validação cruzada: dobra {i} de 5")
        pred[te] = _novo().fit(X.iloc[tr], y[tr]).predict(X.iloc[te])
        passo(avancar=1, msg=f"Dobra {i}/5: erro {np.abs(pred[te] - y[te]).mean() * 100:.1f} pts")
    erro = np.abs(pred - y)
    base_media = float(np.abs(y - np.median(y)).mean())
    por_cat = df.groupby("categoria")["pct"].transform("median")
    base_cat = float(np.abs(por_cat - y).mean())
    erro_r = np.abs(pred * df["valor_ref"] - df["valor_final"])

    # curva de aprendizado: o erro com 20%, 36%... 100% dos dados de treino
    curva = []
    for k, frac in enumerate(np.linspace(0.2, 1, 6), 1):
        erros_f, tam = [], 0
        for i, (tr, te) in enumerate(dobras, 1):
            passo(f"Curva de aprendizado: tamanho {k} de 6, dobra {i} de 5")
            tam = max(int(len(tr) * frac), 20)
            sub = tr[:tam]
            erros_f.append(float(np.abs(_novo().fit(X.iloc[sub], y[sub]).predict(X.iloc[te]) - y[te]).mean()))
            passo(avancar=1)
        curva.append({"n": tam, "mae": round(float(np.mean(erros_f)), 4)})
        passo(msg=f"Com {tam} vendidos: erro {np.mean(erros_f) * 100:.1f} pts")

    passo("Treinando o modelo final com todos os dados")
    modelo = _novo().fit(X, y)
    passo(avancar=1, msg="Modelo final treinado")
    # faixa provavel: quantis 20% e 80% do erro da validacao cruzada (aprox. 60% dos casos caem dentro)
    res = y - pred
    r20, r80 = float(np.quantile(res, 0.2)), float(np.quantile(res, 0.8))
    passo("Medindo o peso de cada variável")
    imp = permutation_importance(modelo, X, y, n_repeats=5, random_state=0, scoring="neg_mean_absolute_error")
    importancias = sorted(({"var": NOMES.get(c, c), "valor": round(float(v), 4)}
                           for c, v in zip(X.columns, imp.importances_mean)), key=lambda r: -r["valor"])

    passo(avancar=4)
    seg = []
    df2 = df.assign(err=erro)
    for tipo, g in df2.groupby(df2["tipo_veiculo"].fillna("Sem tipo")):
        seg.append({"tipo": tipo, "n": int(len(g)), "mae": round(float(g["err"].mean()), 4)})
    seg.sort(key=lambda r: -r["n"])

    dentro = float(np.mean((res >= r20) & (res <= r80)))
    certeza = _tabela_certeza(df, pred, y)
    # erro medido so nos lotes da Vitoria: e o que compara os dois modelos de forma justa
    reg = (df["fora_regiao"] == 0).values
    mae_vit = float(erro[reg].mean()) if reg.any() else None

    met = {
        "treinado_em": datetime.now().isoformat(timespec="seconds"), "n": n,
        "mae_pct": round(float(erro.mean()), 4), "base_media": round(base_media, 4), "base_categoria": round(base_cat, 4),
        "erro_mediano_r": round(float(np.median(erro_r)), 0),
        "erro_rel_mediano": round(float(np.median(erro_r / df["valor_final"])), 4),
        "cobertura_faixa": round(dentro, 3), "curva": curva, "importancias": importancias, "segmentos": seg,
        "escopo": escopo, "n_vitoria": int(reg.sum()), "n_fora": int((~reg).sum()),
        "mae_vitoria": round(mae_vit, 4) if mae_vit is not None else None,
    }
    passo("Salvando")
    PASTA.mkdir(exist_ok=True)
    joblib.dump({"modelo": modelo, "r20": r20, "r80": r80,
                 "categorias": {c: list(X[c].cat.categories) for c in CATEGORICAS},
                 "certeza": certeza, "numericas": NUMERICAS,
                 "oof": {int(a): float(b) for a, b in zip(df["ln"], pred)}}, _arq(escopo, "joblib"))
    _arq(escopo, "json").write_text(json.dumps(met, ensure_ascii=False, indent=1), encoding="utf-8")
    _cache.clear()
    passo(avancar=1)
    return met


# ---------------- certeza de cada previsao ----------------
TOLERANCIA = 0.15  # acertar = errar no maximo 15% do preco de arremate


def _chave_modelo(marca, mod):
    return f"{_norm(marca)}|{_norm(mod)}"


def _faixa_fam(n):
    return "0-2" if n < 3 else "3-9" if n < 10 else "10+"


def _tabela_certeza(df, pred, y):
    """Com os erros da validacao cruzada: em que % das vezes o modelo acertou (erro <= 15% do preco),
    por condicao do lote e por quantos veiculos iguais (mesma marca e modelo) ele ja tinha visto."""
    import numpy as np
    chaves = [_chave_modelo(a, b) for a, b in zip(df["marca"], df["modelo"])]
    cont = {}
    for k in chaves:
        cont[k] = cont.get(k, 0) + 1
    rel = np.abs(pred - y) / y
    grupos = {}
    for k, cat, r in zip(chaves, df["categoria"].map(_norm), rel):
        fam = _faixa_fam(cont[k] - 1)  # sem contar ele mesmo
        for g in (f"{cat}|{fam}", fam, "geral"):
            grupos.setdefault(g, []).append(r)
    tab = {g: [len(v), float(np.mean(np.array(v) <= TOLERANCIA)), float(np.median(v))] for g, v in grupos.items()}
    return {"grupos": tab, "modelos": cont}


def certeza(l, escopo=None):
    """Certeza da previsao de um lote: {'taxa': 0.72, 'erro_rel': 0.08, 'iguais': 12, 'nivel': 'Alta'} ou None."""
    m = _escolher(escopo)
    if not m and prontas() and (escopo is None or escopo == prontas().get("escopo")):
        return (prontas()["lotes"].get(str(l["ln"])) or {}).get("certeza")
    if not m or "certeza" not in m:
        return None
    c = m["certeza"]
    iguais = c["modelos"].get(_chave_modelo(l["marca"], l["modelo"]), 0)
    fam = _faixa_fam(iguais)
    for g in (f"{_norm(l['categoria'])}|{fam}", fam, "geral"):
        n, taxa, erro = c["grupos"].get(g, (0, 0, 0))
        if n >= 20:
            break
    nivel = "Alta" if taxa >= 0.75 else "Média" if taxa >= 0.55 else "Baixa"
    return {"taxa": taxa, "erro_rel": erro, "iguais": iguais, "nivel": nivel}


def _escolher(escopo=None):
    if escopo is not None:
        return _carregar(escopo)
    e = escopo_ativo()
    return _carregar(e) or _carregar("brasil" if e == "vitoria" else "vitoria")


def precisa_treinar(escopo=None):
    m = _carregar(escopo or escopo_ativo())
    return bool(m) and (set(m["categorias"]) != set(CATEGORICAS) or m.get("numericas") != NUMERICAS)


def metricas(escopo=None):
    try:
        return json.loads(_arq(escopo or escopo_ativo(), "json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        p = prontas()
        return (p or {}).get("metricas", {}).get(escopo or escopo_ativo())


_cache = {}


def _carregar(escopo):
    if escopo not in _cache:
        arq = _arq(escopo, "joblib")
        if not arq.exists() or not disponivel():
            return None
        import joblib
        _cache[escopo] = joblib.load(arq)
    return _cache[escopo]


def prever(lotes, escopo=None):
    """lotes: lista de linhas (sqlite3.Row ou dict). Devolve {ln: (pct, pct20, pct80)} ou {}.
    escopo: "vitoria" ou "brasil"; sem escopo usa o escolhido na tela de Previsão (e o outro, se faltar)."""
    if not lotes:
        return {}
    m = _escolher(escopo)
    if not m and prontas() and (escopo is None or escopo == prontas().get("escopo")):
        out = {}
        for l in lotes:
            d = prontas()["lotes"].get(str(l["ln"]))
            if d:
                out[int(l["ln"])] = (*d["p"], d["cego"])
        return out
    if not m:
        return {}
    import pandas as pd
    df = pd.DataFrame([dict(l) for l in lotes])
    df = df[df["valor_ref"].fillna(0) > 0]
    if df.empty:
        return {}
    X = _features(df)
    if set(m["categorias"]) != set(CATEGORICAS) or m.get("numericas") != NUMERICAS:
        return {}  # modelo treinado com outra versao: precisa treinar de novo
    for c in CATEGORICAS:  # mesmas categorias do treino (valor novo vira desconhecido)
        X[c] = pd.Categorical(X[c].astype(str), categories=m["categorias"][c])
    p = m["modelo"].predict(X)
    # lote ja vendido que entrou no treino: usa a previsao da validacao cruzada, feita por um modelo
    # que NAO viu esse lote (senao o modelo "lembra" o preco e acerta na mosca)
    oof = m.get("oof", {})
    out = {}
    for ln, x in zip(df["ln"], p):
        cego = int(ln) in oof
        x = oof.get(int(ln), float(x))
        out[int(ln)] = (float(x), max(float(x + m["r20"]), 0.0), float(x + m["r80"]), cego)
    return out


# ---------------- prontidao / projecao ----------------
def prontidao(escopo="vitoria"):
    """Quantos vendidos ja temos, o ritmo de entrada e quando cada meta e atingida."""
    f = f" AND {SO_REGIAO}" if escopo == "vitoria" else ""
    hoje = date.today()
    inicio = (hoje - timedelta(days=28)).isoformat()
    with conectar() as con:
        total = con.execute("""SELECT COUNT(*) FROM lotes_leilao WHERE vendido=1 AND valor_final>0 AND valor_ref>0
                               AND valor_final/valor_ref BETWEEN 0.03 AND 1.2""" + f).fetchone()[0]
        leiloes = con.execute("""SELECT data_leilao, COUNT(*), COUNT(*) FILTER (WHERE vendido=1) FROM lotes_leilao
                                 WHERE data_leilao>=? AND data_leilao<?""" + f + """ GROUP BY data_leilao HAVING COUNT(*)>=20""",
                              (inicio, hoje.isoformat())).fetchall()
        por_tipo = con.execute("""SELECT COALESCE(tipo_veiculo,'Sem tipo'), COUNT(*),
                                    SUM(CASE WHEN data_leilao>=? THEN 1 ELSE 0 END)
                                  FROM lotes_leilao WHERE vendido=1 AND valor_final>0 AND valor_ref>0""" + f + """
                                  GROUP BY 1 ORDER BY 2 DESC""", (inicio,)).fetchall()
        proximos = con.execute("""SELECT data_leilao, COUNT(*) FROM lotes_leilao WHERE data_leilao>=?""" + f + """
                                  GROUP BY 1 ORDER BY 1""", (hoje.isoformat(),)).fetchall()
    vendidos_28 = sum(r[2] or 0 for r in leiloes)
    n_leiloes = len(leiloes)
    por_dia = vendidos_28 / 28 if vendidos_28 else 0
    por_leilao = vendidos_28 / n_leiloes if n_leiloes else 0
    leiloes_semana = n_leiloes / 4 if n_leiloes else 0

    def projetar(atual, meta, ritmo_dia, ritmo_leilao):
        falta = max(meta - atual, 0)
        if falta == 0:
            return {"meta": meta, "falta": 0, "dias": 0, "data": hoje.isoformat(), "leiloes": 0, "pronto": True}
        if not ritmo_dia:
            return {"meta": meta, "falta": falta, "dias": None, "data": None, "leiloes": None, "pronto": False}
        dias = math.ceil(falta / ritmo_dia)
        return {"meta": meta, "falta": falta, "dias": dias, "data": (hoje + timedelta(days=dias)).isoformat(),
                "leiloes": math.ceil(falta / ritmo_leilao) if ritmo_leilao else None, "pronto": False}

    tipos = []
    for tipo, n, n28 in por_tipo:
        r_dia = (n28 or 0) / 28
        r_lei = (n28 or 0) / n_leiloes if n_leiloes else 0
        tipos.append({"tipo": tipo, "n": n, "por_leilao": round(r_lei, 1),
                      "proj": projetar(n, META_SEGMENTO, r_dia, r_lei)})
    return {
        "total": total, "vendidos_28": vendidos_28, "leiloes_28": n_leiloes,
        "por_dia": round(por_dia, 1), "por_leilao": round(por_leilao, 1), "leiloes_semana": round(leiloes_semana, 1),
        "minima": projetar(total, META_MINIMA, por_dia, por_leilao),
        "boa": projetar(total, META_BOA, por_dia, por_leilao),
        "tipos": tipos, "proximos": [{"data": d, "lotes": n} for d, n in proximos],
    }
