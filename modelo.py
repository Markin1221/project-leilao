"""Modelo de previsao do valor de arremate (em % da FIPE).

Alvo: valor_final / valor_ref (FIPE). Prever a % e multiplicar pela FIPE generaliza
melhor que prever o valor em reais (carros de R$ 15 mil e de R$ 150 mil no mesmo modelo).
Usa gradient boosting com variaveis categoricas nativas; a faixa vem dos erros da validacao cruzada.
"""
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

from db import conectar

PASTA = Path(__file__).parent / "modelo"
ARQ_MODELO = PASTA / "modelo.joblib"
ARQ_METRICAS = PASTA / "metricas.json"

CATEGORICAS = ["tipo_veiculo", "categoria", "dano", "condicao", "combustivel", "tipo_documento",
               "marca", "comitente", "tipo_chassi", "patio_leilao"]
NUMERICAS = ["idade", "log_fipe", "fora_patio", "tem_chave"]

# metas de quantidade de vendidos (com preco) para treinar
META_MINIMA = 300      # primeiro modelo util: ja bate a media por categoria
META_BOA = 1000        # modelo estavel, com segmentos (motos, picapes, SUVs) bem representados
META_SEGMENTO = 300    # para um modelo so de um tipo (ex.: so motos)

NOMES = {"tipo_veiculo": "Tipo", "categoria": "Condição do lote", "dano": "Monta", "condicao": "Funcionamento",
         "combustivel": "Combustível", "tipo_documento": "Documento", "marca": "Marca", "comitente": "Comitente",
         "tipo_chassi": "Chassi", "idade": "Idade", "log_fipe": "Valor FIPE", "fora_patio": "Fora do pátio",
         "tem_chave": "Tem chave", "patio_leilao": "Pátio do leilão"}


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


def _features(df):
    import numpy as np
    import pandas as pd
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
    return X


def _dados_treino():
    import pandas as pd
    with conectar() as con:
        df = pd.read_sql("""SELECT * FROM lotes_leilao WHERE vendido=1 AND valor_final>0 AND valor_ref>0""", con)
    df["pct"] = df["valor_final"] / df["valor_ref"]
    # tira valores claramente errados (lance simbolico, erro de cadastro)
    return df[(df["pct"] > 0.03) & (df["pct"] < 1.2)].copy()


def _novo():
    from sklearn.ensemble import HistGradientBoostingRegressor
    return HistGradientBoostingRegressor(loss="absolute_error", categorical_features="from_dtype", max_iter=300,
                                         learning_rate=0.05, min_samples_leaf=10, random_state=0)


def treinar():
    """Treina, avalia com validacao cruzada e salva. Devolve as metricas."""
    import joblib
    import numpy as np
    from sklearn.inspection import permutation_importance
    from sklearn.model_selection import KFold, cross_val_predict, learning_curve

    df = _dados_treino()
    n = len(df)
    if n < 80:
        raise ValueError(f"Só {n} vendidos com preço. Precisa de pelo menos 80 para treinar.")
    X, y = _features(df), df["pct"].values
    cv = KFold(5, shuffle=True, random_state=0)

    pred = cross_val_predict(_novo(), X, y, cv=cv)
    erro = np.abs(pred - y)
    base_media = float(np.abs(y - np.median(y)).mean())
    por_cat = df.groupby("categoria")["pct"].transform("median")
    base_cat = float(np.abs(por_cat - y).mean())
    erro_r = np.abs(pred * df["valor_ref"] - df["valor_final"])

    tam, _, te = learning_curve(_novo(), X, y, cv=cv, train_sizes=np.linspace(0.2, 1, 6),
                                scoring="neg_mean_absolute_error")
    curva = [{"n": int(a), "mae": round(float(-b), 4)} for a, b in zip(tam, te.mean(1))]

    modelo = _novo().fit(X, y)
    # faixa provavel: quantis 20% e 80% do erro da validacao cruzada (aprox. 60% dos casos caem dentro)
    res = y - pred
    r20, r80 = float(np.quantile(res, 0.2)), float(np.quantile(res, 0.8))
    imp = permutation_importance(modelo, X, y, n_repeats=5, random_state=0, scoring="neg_mean_absolute_error")
    importancias = sorted(({"var": NOMES.get(c, c), "valor": round(float(v), 4)}
                           for c, v in zip(X.columns, imp.importances_mean)), key=lambda r: -r["valor"])

    seg = []
    df2 = df.assign(err=erro)
    for tipo, g in df2.groupby(df2["tipo_veiculo"].fillna("Sem tipo")):
        seg.append({"tipo": tipo, "n": int(len(g)), "mae": round(float(g["err"].mean()), 4)})
    seg.sort(key=lambda r: -r["n"])

    dentro = float(np.mean((res >= r20) & (res <= r80)))

    met = {
        "treinado_em": datetime.now().isoformat(timespec="seconds"), "n": n,
        "mae_pct": round(float(erro.mean()), 4), "base_media": round(base_media, 4), "base_categoria": round(base_cat, 4),
        "erro_mediano_r": round(float(np.median(erro_r)), 0),
        "erro_rel_mediano": round(float(np.median(erro_r / df["valor_final"])), 4),
        "cobertura_faixa": round(dentro, 3), "curva": curva, "importancias": importancias, "segmentos": seg,
    }
    PASTA.mkdir(exist_ok=True)
    joblib.dump({"modelo": modelo, "r20": r20, "r80": r80,
                 "categorias": {c: list(X[c].cat.categories) for c in CATEGORICAS}}, ARQ_MODELO)
    ARQ_METRICAS.write_text(json.dumps(met, ensure_ascii=False, indent=1), encoding="utf-8")
    _cache.clear()
    return met


def precisa_treinar():
    m = _carregar()
    return bool(m) and set(m["categorias"]) != set(CATEGORICAS)


def metricas():
    try:
        return json.loads(ARQ_METRICAS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_cache = {}


def _carregar():
    if "m" not in _cache:
        if not ARQ_MODELO.exists() or not disponivel():
            return None
        import joblib
        _cache["m"] = joblib.load(ARQ_MODELO)
    return _cache["m"]


def prever(lotes):
    """lotes: lista de linhas (sqlite3.Row ou dict). Devolve {ln: (pct, pct20, pct80)} ou {}."""
    m = _carregar()
    if not m or not lotes:
        return {}
    import pandas as pd
    df = pd.DataFrame([dict(l) for l in lotes])
    df = df[df["valor_ref"].fillna(0) > 0]
    if df.empty:
        return {}
    X = _features(df)
    if set(m["categorias"]) != set(CATEGORICAS):
        return {}  # modelo treinado com outra versao: precisa treinar de novo
    for c in CATEGORICAS:  # mesmas categorias do treino (valor novo vira desconhecido)
        X[c] = pd.Categorical(X[c].astype(str), categories=m["categorias"][c])
    p = m["modelo"].predict(X)
    return {int(ln): (float(x), max(float(x + m["r20"]), 0.0), float(x + m["r80"]))
            for ln, x in zip(df["ln"], p)}


# ---------------- prontidao / projecao ----------------
def prontidao():
    """Quantos vendidos ja temos, o ritmo de entrada e quando cada meta e atingida."""
    hoje = date.today()
    inicio = (hoje - timedelta(days=28)).isoformat()
    with conectar() as con:
        total = con.execute("""SELECT COUNT(*) FROM lotes_leilao WHERE vendido=1 AND valor_final>0 AND valor_ref>0
                               AND valor_final/valor_ref BETWEEN 0.03 AND 1.2""").fetchone()[0]
        leiloes = con.execute("""SELECT data_leilao, COUNT(*), SUM(vendido=1) FROM lotes_leilao
                                 WHERE data_leilao>=? AND data_leilao<? GROUP BY data_leilao HAVING COUNT(*)>=20""",
                              (inicio, hoje.isoformat())).fetchall()
        por_tipo = con.execute("""SELECT COALESCE(tipo_veiculo,'Sem tipo'), COUNT(*),
                                    SUM(CASE WHEN data_leilao>=? THEN 1 ELSE 0 END)
                                  FROM lotes_leilao WHERE vendido=1 AND valor_final>0 AND valor_ref>0
                                  GROUP BY 1 ORDER BY 2 DESC""", (inicio,)).fetchall()
        proximos = con.execute("""SELECT data_leilao, COUNT(*) FROM lotes_leilao WHERE data_leilao>=?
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
