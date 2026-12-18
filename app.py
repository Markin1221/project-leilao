import re
from datetime import date
from pathlib import Path

from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for

import fipe
import mercado
import modelo
from config import carregar
from calc import CATEGORIAS, analisar, brl, padroes, parse_br
from db import ONLINE, SO_REGIAO, conectar, iniciar

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True


# ---------------- site online (Vercel): so leitura e com senha ----------------
_banco_pronto = False


@app.before_request
def guarda_online():
    if not ONLINE:
        return None
    import os
    from flask import Response
    global _banco_pronto
    if not _banco_pronto:  # banco novo (ainda sem a migracao): cria as tabelas para o site abrir
        try:
            iniciar()
            _banco_pronto = True
        except Exception as e:
            return render_template("so_leitura.html", titulo="O site não conseguiu abrir o banco",
                                   msg=_explica_erro(e)), 500
    # o que precisa do navegador (robo) ou do modelo so roda no PC
    if request.endpoint in ("modelo_treinar", "favoritos_conferir", "modelo_usar"):
        return render_template("so_leitura.html", msg="Isso usa o navegador ou o modelo, que ficam no PC. "
                               "Faça pelo Arremate do PC; o resultado aparece aqui na próxima sincronização."), 403
    return None


# ---------------- contas ----------------
def _chave_sessao():
    import hashlib
    import os
    from db import url_banco
    base = os.environ.get("SECRET_KEY") or url_banco(obrigatorio=False)
    if not base:  # PC sem Postgres: segredo guardado num arquivo local
        arq = Path(__file__).parent / ".segredo"
        if not arq.exists():
            arq.write_text(os.urandom(32).hex(), encoding="utf-8")
        base = arq.read_text(encoding="utf-8")
    return hashlib.sha256(("arremate:" + base).encode("utf-8")).hexdigest()


app.secret_key = _chave_sessao()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=ONLINE, PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 180)

LIVRES = {"entrar", "cadastrar", "static"}


def usuario_atual():
    if "usuario" not in g:
        g.usuario = None
        if session.get("uid"):
            with conectar() as con:
                g.usuario = con.execute("SELECT id, usuario, nome, trocar_senha, admin FROM usuarios WHERE id=?",
                                        (session["uid"],)).fetchone()
    return g.usuario


def uid():
    return usuario_atual()["id"]


_contas_prontas = False


@app.before_request
def exige_login():
    global _contas_prontas
    if not _contas_prontas:  # cria a tabela de contas e o adm, se faltar
        iniciar()
        _contas_prontas = True
    if request.endpoint in LIVRES or request.endpoint is None:
        return None
    u = usuario_atual()
    if not u:
        return redirect(url_for("entrar", volta=request.full_path if request.method == "GET" else None))
    if u["trocar_senha"] and request.endpoint not in ("trocar_senha", "sair"):
        return redirect(url_for("trocar_senha"))
    # so mexe no que e seu: compra, gasto e manutencao de outra conta dao 404
    va = request.view_args or {}
    checar = []
    if "mid" in va:
        checar.append(("SELECT 1 FROM motos WHERE id=? AND usuario_id=?", va["mid"]))
    if "gid" in va:
        checar.append(("SELECT 1 FROM gastos x JOIN motos m ON m.id=x.moto_id WHERE x.id=? AND m.usuario_id=?",
                       va["gid"]))
    if "id" in va and "manutenc" in (request.endpoint or ""):
        checar.append(("SELECT 1 FROM manutencoes x JOIN motos m ON m.id=x.moto_id WHERE x.id=? AND m.usuario_id=?",
                       va["id"]))
    if request.method == "POST" and request.form.get("moto_id"):
        checar.append(("SELECT 1 FROM motos WHERE id=? AND usuario_id=?", request.form.get("moto_id", type=int) or 0))
    if request.endpoint in ("favoritos_central", "favoritos_testar") and not u["admin"]:
        abort(403)
    if checar:
        with conectar() as con:
            for sql, id_ in checar:
                if not con.execute(sql, (id_, u["id"])).fetchone():
                    abort(404)
    return None


def _volta_segura(v):
    return v if v and v.startswith("/") and not v.startswith("//") else url_for("painel")


@app.route("/entrar", methods=["GET", "POST"])
def entrar():
    from werkzeug.security import check_password_hash
    volta = request.values.get("volta")
    erro = None
    if request.method == "POST":
        nome = (request.form.get("usuario") or "").strip().lower()
        senha = (request.form.get("senha") or "").strip()
        with conectar() as con:
            u = con.execute("SELECT id, senha_hash FROM usuarios WHERE usuario=?", (nome,)).fetchone()
        if u and check_password_hash(u["senha_hash"], senha):
            session.clear()
            session.permanent = True
            session["uid"] = u["id"]
            return redirect(_volta_segura(volta))
        erro = "Usuário ou senha errados."
    return render_template("entrar.html", modo="entrar", volta=volta or "", erro=erro,
                           usuario=request.form.get("usuario", ""), resumo=_resumo_entrada())


@app.route("/cadastrar", methods=["GET", "POST"])
def cadastrar():
    from datetime import datetime
    from werkzeug.security import generate_password_hash
    erro = None
    f = request.form
    if request.method == "POST":
        nome = (f.get("usuario") or "").strip().lower()
        senha = (f.get("senha") or "").strip()
        if not re.fullmatch(r"[a-z0-9._-]{3,30}", nome):
            erro = "Usuário: de 3 a 30 letras sem acento, números, ponto, traço ou _."
        elif len(senha) < 6:
            erro = "A senha precisa de pelo menos 6 caracteres."
        elif senha != (f.get("senha2") or "").strip():
            erro = "As duas senhas não são iguais."
        else:
            with conectar() as con:
                if con.execute("SELECT 1 FROM usuarios WHERE usuario=?", (nome,)).fetchone():
                    erro = "Esse usuário já existe. Escolha outro."
                else:
                    con.execute("""INSERT INTO usuarios (usuario, nome, senha_hash, trocar_senha, admin, criado_em)
                                   VALUES (?,?,?,0,0,?)""", (nome, (f.get("nome") or "").strip() or nome,
                                                           generate_password_hash(senha),
                                                           datetime.now().isoformat(timespec="seconds")))
                    novo = con.execute("SELECT id FROM usuarios WHERE usuario=?", (nome,)).fetchone()[0]
            if not erro:
                session.clear()
                session.permanent = True
                session["uid"] = novo
                return redirect(url_for("painel"))
    return render_template("entrar.html", modo="cadastrar", erro=erro, usuario=f.get("usuario", ""),
                           nome=f.get("nome", ""), resumo=_resumo_entrada())


@app.route("/trocar-senha", methods=["GET", "POST"])
def trocar_senha():
    from werkzeug.security import check_password_hash, generate_password_hash
    u = usuario_atual()
    erro = None
    if request.method == "POST":
        atual = (request.form.get("atual") or "").strip()
        nova = (request.form.get("senha") or "").strip()
        with conectar() as con:
            h = con.execute("SELECT senha_hash FROM usuarios WHERE id=?", (u["id"],)).fetchone()[0]
            if not check_password_hash(h, atual):
                erro = "A senha atual está errada."
            elif len(nova) < 6:
                erro = "A senha nova precisa de pelo menos 6 caracteres."
            elif nova != (request.form.get("senha2") or "").strip():
                erro = "As duas senhas novas não são iguais."
            elif nova == atual:
                erro = "A senha nova precisa ser diferente da atual."
            else:
                con.execute("UPDATE usuarios SET senha_hash=?, trocar_senha=0 WHERE id=?",
                            (generate_password_hash(nova), u["id"]))
                return redirect(url_for("painel"))
    return render_template("entrar.html", modo="trocar", erro=erro, obrigatorio=bool(u["trocar_senha"]),
                           conta=u, resumo=_resumo_entrada())


@app.route("/sair")
def sair():
    session.clear()
    return redirect(url_for("entrar"))


def _resumo_entrada():
    """Numeros do lado da tela de login."""
    try:
        with conectar() as con:
            r = con.execute(f"""SELECT COUNT(*) FILTER (WHERE data_leilao >= ? AND valor_final IS NULL),
                                       COUNT(*) FILTER (WHERE vendido = 1), MIN(data_leilao) FILTER (WHERE data_leilao >= ?)
                                FROM lotes_leilao WHERE {SO_REGIAO}""", (hoje(), hoje())).fetchone()
        return {"abertos": r[0] or 0, "vendidos": r[1] or 0, "proximo": r[2]}
    except Exception:
        return None


@app.context_processor
def conta_no_menu():
    try:
        return {"conta": usuario_atual() if session.get("uid") else None}
    except Exception:
        return {"conta": None}


def _explica_erro(e):
    texto = str(e)
    if "DATABASE_URL" in texto or "endereço do Postgres" in texto:
        return ("Falta a variável DATABASE_URL na Vercel. Em Settings → Environment Variables, crie DATABASE_URL "
                "com a Connection string do Neon e faça o deploy de novo (Deployments → Redeploy).")
    if "password authentication" in texto or "authentication failed" in texto:
        return "A senha da DATABASE_URL está errada. Copie a Connection string de novo no Neon."
    if "could not translate host" in texto or "timeout" in texto.lower():
        return "Não consegui chegar no Neon. Confira se a DATABASE_URL está completa (com ?sslmode=require)."
    return f"Erro: {type(e).__name__}: {texto[:400]}"


@app.errorhandler(500)
def erro_interno(e):
    original = getattr(e, "original_exception", None) or e
    return render_template("so_leitura.html", titulo="Deu erro nesta página", msg=_explica_erro(original)), 500


@app.context_processor
def dados_online():
    if not ONLINE:
        return {"online": False}
    try:
        with conectar() as con:
            ult = con.execute("SELECT MAX(atualizado_em) FROM lotes_leilao").fetchone()[0]
    except Exception:
        ult = None
    return {"online": True, "online_atualizado": ult}

app.jinja_env.auto_reload = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
app.jinja_env.filters["brl"] = brl
def nome_bonito(t):
    """'2017 HONDA XRE 300' -> '2017 Honda XRE 300'; siglas e codigos ficam em maiusculas."""
    def w(x):
        if x.upper() in ("DE", "DA", "DO", "DOS", "DAS", "E"):
            return x.lower()
        if any(c.isdigit() for c in x) or len(x) <= 3 or "-" in x:
            return x.upper() if len(x) <= 3 else x
        return x.capitalize()
    return " ".join(w(x) for x in str(t or "").split())


app.jinja_env.filters["nome"] = nome_bonito
app.jinja_env.filters["pct"] = lambda v, casas=0: "-" if v is None else f"{v * 100:.{casas}f}%".replace(".", ",")
app.jinja_env.filters["data_br"] = lambda v: f"{v[8:10]}/{v[5:7]}/{v[:4]}" if v and len(v) >= 10 else (v or "-")
app.jinja_env.filters["int_br"] = lambda v: "-" if v is None else f"{v:,.0f}".replace(",", ".")
app.jinja_env.filters["brl100"] = lambda v: brl(round(v / 100) * 100) if v else brl(v)

CAMPOS_CALC = ["fipe", "revenda", "fator", "lance", "comissao_pct", "taxas", "debitos", "manutencao",
               "reserva_pct", "documentacao", "frete", "outros", "margem_alvo"]


def hoje():
    return date.today().isoformat()


def resumo_moto(con, m):
    gastos = con.execute("SELECT COALESCE(SUM(valor),0) FROM gastos WHERE moto_id=?", (m["id"],)).fetchone()[0]
    custo = (m["valor_arremate"] or 0) + gastos
    fim = m["data_venda"] or hoje()
    dias = (date.fromisoformat(fim) - date.fromisoformat(m["data_compra"])).days if m["data_compra"] else 0
    lucro = (m["valor_venda"] - custo) if m["valor_venda"] is not None else None
    return {**dict(m), "custo": custo, "gastos": gastos, "dias": dias, "lucro": lucro,
            "categoria_nome": CATEGORIAS.get(m["categoria"], m["categoria"] or "-")}


@app.route("/")
def painel():
    with conectar() as con:
        motos = [resumo_moto(con, m) for m in con.execute("SELECT * FROM motos WHERE usuario_id=? ORDER BY data_compra DESC, id DESC", (uid(),))]
    estoque = [m for m in motos if m["valor_venda"] is None]
    vendidas = [m for m in motos if m["valor_venda"] is not None]
    totais = {
        "parado": sum(m["custo"] for m in estoque),
        "lucro": sum(m["lucro"] for m in vendidas),
        "vendidas": len(vendidas),
        "margem": (sum(m["lucro"] for m in vendidas) / (sum(m["custo"] for m in vendidas) or 1)) if vendidas else 0,
    }
    with conectar() as con:
        prox = con.execute("""SELECT data_leilao, COUNT(*), COUNT(*) FILTER (WHERE tipo_veiculo='Motos') FROM lotes_leilao
                              WHERE data_leilao>=? AND valor_final IS NULL AND COALESCE(fora_regiao,0)=0
                              GROUP BY 1 ORDER BY 1 LIMIT 3""",
                           (hoje(),)).fetchall()
        desde = date.fromordinal(date.today().toordinal() - 30).isoformat()
        merc = con.execute("""SELECT COUNT(*), COUNT(*) FILTER (WHERE vendido=1), COUNT(*) FILTER (WHERE vendido=0) FROM lotes_leilao
                              WHERE data_leilao>=? AND data_leilao<=? AND COALESCE(fora_regiao,0)=0""", (desde, hoje())).fetchone()
        pcts = sorted(r[0] for r in con.execute("""SELECT valor_final/valor_ref FROM lotes_leilao WHERE vendido=1
                      AND valor_ref>0 AND data_leilao>=? AND valor_final/valor_ref BETWEEN 0.03 AND 1.2
                      AND COALESCE(fora_regiao,0)=0""", (desde,)))
    mercado30 = {"lotes": merc[0] or 0, "vendidos": merc[1] or 0,
                 "taxa": (merc[1] or 0) / ((merc[1] or 0) + (merc[2] or 0)) if (merc[1] or merc[2]) else None,
                 "mediana": pcts[len(pcts) // 2] if pcts else None}
    alertas = []
    with conectar() as con:
        for mo in estoque:
            for it in situacao_manutencao(con, mo)["itens"]:
                if it["status"] in ("vencida", "perto"):
                    alertas.append({"m": mo, **it})
    return render_template("painel.html", estoque=estoque, vendidas=vendidas, t=totais,
                           proximos=prox, m30=mercado30, met=modelo.metricas(), alertas=alertas)


@app.route("/calculadora", methods=["GET", "POST"])
def calculadora():
    form = request.form if request.method == "POST" else request.args
    dados = {"categoria": form.get("categoria", "financiamento"), "descricao": form.get("descricao", ""),
             "ano": form.get("ano", ""), "lote": form.get("lote", "")}
    cfg = carregar()
    defaults = {"comissao_pct": cfg["comissao_pct"], "margem_alvo": cfg["margem_alvo"],
                "reserva_pct": cfg["reserva_pct"], "taxas": cfg["taxas_padrao"],
                "documentacao": cfg["documentacao_padrao"]}
    for c in CAMPOS_CALC:
        dados[c] = parse_br(form.get(c), defaults.get(c, 0))
    total_pago = parse_br(form.get("total_pago"))
    dados["total_pago"] = total_pago
    if total_pago and dados["lance"] and total_pago >= dados["lance"]:
        # valor real da Copart: comissao e taxas = total - lance
        dados["comissao_pct"] = 0
        dados["taxas"] = total_pago - dados["lance"]
    res = analisar(dados, cfg) if dados["fipe"] or dados["revenda"] else None
    return render_template("calculadora.html", d=dados, r=res, categorias=CATEGORIAS, raw=form,
                           defaults=defaults, pad=padroes(dados["categoria"], cfg),
                           cfg_p={"venda": cfg["pessimista_venda_pct"], "manut": cfg["pessimista_manutencao_x"]})


GASTO_LEILAO = "Comissão e taxas do leilão (total pago - lance)"


def gravar_pago_leilao(con, mid, lance, total, data):
    """Guarda a diferenca entre o total pago a Copart e o lance como um gasto unico."""
    con.execute("DELETE FROM gastos WHERE moto_id=? AND descricao=?", (mid, GASTO_LEILAO))
    if total and total > lance:
        con.execute("INSERT INTO gastos (moto_id, data, tipo, descricao, valor) VALUES (?,?,?,?,?)",
                    (mid, data, "Leilao", GASTO_LEILAO, round(total - lance, 2)))


@app.route("/motos/registrar", methods=["GET", "POST"])
def moto_registrar():
    """Registrar uma compra com o lance e o total pago a Copart."""
    import copart
    cfg = carregar()
    if request.method == "POST":
        f = request.form
        lance, total = parse_br(f.get("lance")), parse_br(f.get("total"))
        data = f.get("data_compra") or hoje()
        with conectar() as con:
            cur = con.execute(
                """INSERT INTO motos (descricao, ano, placa, lote, categoria, data_compra, valor_arremate,
                   fipe, revenda_alvo, obs, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (f.get("descricao") or "Veículo sem nome", f.get("ano"), f.get("placa"), f.get("lote"),
                 f.get("categoria"), data, lance, parse_br(f.get("fipe")), parse_br(f.get("revenda")),
                 f.get("obs"), uid()))
            mid = cur.lastrowid
            gravar_pago_leilao(con, mid, lance, total, data)
        return redirect(url_for("moto", mid=mid))

    # GET: pre-preenche a partir de um lote salvo (?ln=codigo ou link)
    pre = {"categoria": "financiamento"}
    ln = copart.num_lote(request.args.get("ln", ""))
    if ln:
        with conectar() as con:
            l = con.execute("SELECT * FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()
            if l:
                d, r, fora, tip = analisar_lote(con, l, cfg)
                pre = {"lote": ln, "descricao": nome_bonito(l["descricao"]), "ano": l["ano"],
                       "fipe": l["valor_ref"], "categoria": d["categoria"],
                       "revenda": round(r["revenda"] / 100) * 100 if r["revenda"] else "",
                       "lance": l["valor_final"] if l["vendido"] else ""}
    return render_template("registrar.html", pre=pre, categorias=CATEGORIAS, hoje=hoje())


@app.route("/motos/<int:mid>/compra", methods=["POST"])
def moto_compra(mid):
    """Corrige o lance e o total pago de uma moto ja cadastrada."""
    f = request.form
    lance, total = parse_br(f.get("lance")), parse_br(f.get("total"))
    with conectar() as con:
        m = con.execute("SELECT data_compra FROM motos WHERE id=?", (mid,)).fetchone()
        con.execute("UPDATE motos SET valor_arremate=? WHERE id=?", (lance, mid))
        if total:
            gravar_pago_leilao(con, mid, lance, total, m["data_compra"] if m else hoje())
    return redirect(url_for("moto", mid=mid) + "#venda")


@app.route("/motos/nova", methods=["POST"])
def moto_nova():
    f = request.form
    lance = parse_br(f.get("lance"))
    total_pago = parse_br(f.get("total_pago"))
    with conectar() as con:
        cur = con.execute(
            """INSERT INTO motos (descricao, ano, placa, lote, categoria, data_compra, valor_arremate, fipe, revenda_alvo,
               obs, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (f.get("descricao") or "Moto sem nome", f.get("ano"), f.get("placa"), f.get("lote"),
             f.get("categoria"), f.get("data_compra") or hoje(), lance, parse_br(f.get("fipe")),
             parse_br(f.get("revenda")), f.get("obs"), uid()),
        )
        mid = cur.lastrowid
        if total_pago and total_pago >= lance:
            gravar_pago_leilao(con, mid, lance, total_pago, f.get("data_compra") or hoje())
            iniciais = [("Debitos", "Debitos do veiculo", parse_br(f.get("debitos")))]
        else:
          # custos que ja sao conhecidos na hora da compra
          iniciais = [("Leilao", "Comissao do leiloeiro", lance * parse_br(f.get("comissao_pct"), 5) / 100),
                    ("Leilao", "Taxas do leilao (adm/patio)", parse_br(f.get("taxas"))),
                    ("Debitos", "Debitos do veiculo", parse_br(f.get("debitos")))]
        for tipo, desc, v in iniciais:
            if v:
                con.execute("INSERT INTO gastos (moto_id, data, tipo, descricao, valor) VALUES (?,?,?,?,?)",
                            (mid, f.get("data_compra") or hoje(), tipo, desc, round(v, 2)))
    return redirect(url_for("moto", mid=mid))


@app.route("/motos/<int:mid>")
def moto(mid):
    with conectar() as con:
        m = con.execute("SELECT * FROM motos WHERE id=?", (mid,)).fetchone()
        if not m:
            return redirect(url_for("painel"))
        gastos = con.execute("SELECT * FROM gastos WHERE moto_id=? ORDER BY data, id", (mid,)).fetchall()
        r = resumo_moto(con, m)
        taxa = con.execute("SELECT COALESCE(SUM(valor),0) FROM gastos WHERE moto_id=? AND tipo='Leilao'",
                           (mid,)).fetchone()[0]
        manut = situacao_manutencao(con, m)
        carro = eh_carro(con, m)
    return render_template("moto.html", m=r, gastos=gastos, hoje=hoje(),
                           pago_leilao=(m["valor_arremate"] or 0) + taxa, taxa_leilao=taxa,
                           manut=manut, carro=carro, erro=request.args.get("erro"))


TIPOS_GASTO = ["Manutenção", "Peças", "Mão de obra", "Documentação", "Vistoria", "Débitos (IPVA, multas)", "Frete / guincho",
               "Limpeza / estética", "Anúncio", "Combustível", "Leilao", "Outro"]
app.jinja_env.globals["TIPOS_GASTO"] = TIPOS_GASTO


@app.route("/motos/<int:mid>/gasto", methods=["POST"])
def gasto_novo(mid):
    f = request.form
    valor = parse_br(f.get("valor"))
    if valor:
        with conectar() as con:
            con.execute("INSERT INTO gastos (moto_id, data, tipo, descricao, valor) VALUES (?,?,?,?,?)",
                        (mid, f.get("data") or hoje(), f.get("tipo"), f.get("descricao"), valor))
    volta = f.get("volta")
    return redirect(volta if volta and volta.startswith("/") else url_for("moto", mid=mid))


@app.route("/gastos", methods=["GET", "POST"])
def gastos():
    if request.method == "POST":  # novo gasto escolhendo o veiculo
        f = request.form
        mid, valor = f.get("moto_id", type=int), parse_br(f.get("valor"))
        if not mid or not valor:
            return redirect(url_for("gastos", erro="Escolha o veículo e informe o valor."))
        with conectar() as con:
            con.execute("INSERT INTO gastos (moto_id, data, tipo, descricao, valor) VALUES (?,?,?,?,?)",
                        (mid, f.get("data") or hoje(), f.get("tipo"), f.get("descricao"), valor))
        return redirect(url_for("gastos", v=f.get("filtro_v") or None, msg="Gasto lançado.", ult=mid))
    a = request.args
    where, args = ["m.usuario_id=?"], [uid()]
    if a.get("v"):
        where.append("g.moto_id=?"); args.append(a.get("v", type=int))
    if a.get("tipo"):
        where.append("g.tipo=?"); args.append(a["tipo"])
    if a.get("de"):
        where.append("g.data>=?"); args.append(a["de"])
    if a.get("ate"):
        where.append("g.data<=?"); args.append(a["ate"])
    with conectar() as con:
        veiculos = [resumo_moto(con, m) for m in con.execute(
            "SELECT * FROM motos WHERE usuario_id=? ORDER BY valor_venda IS NOT NULL, data_compra DESC", (uid(),))]
        linhas = con.execute(f"""SELECT g.*, m.descricao AS veiculo, m.ano FROM gastos g JOIN motos m ON m.id=g.moto_id
                                 WHERE {' AND '.join(where)} ORDER BY g.data DESC, g.id DESC""", args).fetchall()
        por_tipo = con.execute(f"""SELECT g.tipo, SUM(g.valor) total, COUNT(*) n FROM gastos g
                                   JOIN motos m ON m.id=g.moto_id WHERE {' AND '.join(where)} GROUP BY g.tipo ORDER BY total DESC""", args).fetchall()
    mes = date.today().isoformat()[:7]
    tot = {"total": sum(l["valor"] for l in linhas), "n": len(linhas),
           "mes": sum(l["valor"] for l in linhas if (l["data"] or "").startswith(mes))}
    return render_template("gastos.html", veiculos=veiculos, linhas=linhas, por_tipo=por_tipo, tot=tot, a=a,
                           hoje=hoje(), msg=a.get("msg"), erro=a.get("erro"),
                           escolhido=a.get("ult", type=int) or a.get("v", type=int))


@app.route("/gastos/<int:gid>/editar", methods=["GET", "POST"])
def gasto_editar(gid):
    volta = request.values.get("volta")
    volta = volta if volta and volta.startswith("/") else None
    with conectar() as con:
        g = con.execute("SELECT * FROM gastos WHERE id=?", (gid,)).fetchone()
        if not g:
            return redirect(volta or url_for("gastos", erro="Gasto não encontrado."))
        if request.method == "POST":
            f = request.form
            valor = parse_br(f.get("valor"))
            if not valor or not f.get("moto_id", type=int):
                return redirect(url_for("gasto_editar", gid=gid, volta=volta, erro="Informe o veículo e o valor."))
            con.execute("UPDATE gastos SET moto_id=?, data=?, tipo=?, descricao=?, valor=? WHERE id=?",
                        (f.get("moto_id", type=int), f.get("data") or g["data"], f.get("tipo"), f.get("descricao"), valor, gid))
            return redirect(volta or url_for("gastos", msg="Gasto atualizado."))
        veiculos = con.execute("SELECT id, descricao, ano, valor_venda FROM motos WHERE usuario_id=? ORDER BY data_compra DESC",
                               (uid(),)).fetchall()
    return render_template("gasto_editar.html", g=g, veiculos=veiculos, volta=volta, erro=request.args.get("erro"))


@app.route("/gastos/<int:gid>/remover", methods=["POST"])
def gasto_remover(gid):
    with conectar() as con:
        row = con.execute("SELECT moto_id FROM gastos WHERE id=?", (gid,)).fetchone()
        con.execute("DELETE FROM gastos WHERE id=?", (gid,))
    volta = request.form.get("volta")
    if volta and volta.startswith("/"):
        return redirect(volta)
    return redirect(url_for("moto", mid=row["moto_id"]) if row else url_for("painel"))


@app.route("/motos/<int:mid>/venda", methods=["POST"])
def moto_venda(mid):
    f = request.form
    valor = f.get("valor_venda", "").strip()
    with conectar() as con:
        if valor:
            con.execute("UPDATE motos SET valor_venda=?, data_venda=? WHERE id=?",
                        (parse_br(valor), f.get("data_venda") or hoje(), mid))
        else:  # desfazer venda
            con.execute("UPDATE motos SET valor_venda=NULL, data_venda=NULL WHERE id=?", (mid,))
    return redirect(url_for("moto", mid=mid) + "#venda")


@app.route("/motos/<int:mid>/remover", methods=["POST"])
def moto_remover(mid):
    with conectar() as con:
        con.execute("DELETE FROM motos WHERE id=?", (mid,))
    return redirect(url_for("painel"))


# ---------------- Copart ----------------
def categoria_lote(l):
    cat, dano = (l["categoria"] or "").upper(), (l["dano"] or "").upper()
    doc = (l.get("tipo_documento") if isinstance(l, dict) else (l["tipo_documento"] if "tipo_documento" in l.keys() else "")) or ""
    if "GRANDE" in dano or "IRRECUP" in dano or "IRRECUP" in doc.upper() or "SUCATA" in doc.upper():
        return "sucata"
    if "MÉDIA" in dano or "MEDIA" in dano:
        return "media"
    if "PEQUENA" in dano:
        return "pequena"
    if "ROUBO" in cat or "FURTO" in cat:
        return "roubo"
    if "FINANC" in cat:
        return "financiamento"
    return "pequena"  # colisao sem classificacao: conservador


def pct_tipico(con, l):
    """Quanto (% da referencia) essa moto costuma sair no leilao, pelo historico."""
    q = """SELECT AVG(valor_final / valor_ref), COUNT(*) FROM lotes_leilao
           WHERE vendido = 1 AND valor_final > 0 AND valor_ref > 0 AND COALESCE(fora_regiao,0)=0 AND {}"""
    for filtro, args, nome in (("marca=? AND modelo=?", (l["marca"], l["modelo"]), "mesmo modelo"),
                               ("categoria=?", (l["categoria"],), "mesma categoria")):
        pct, n = con.execute(q.format(filtro), args).fetchone()
        if n:
            return pct, n, nome
    return None, 0, None


def analisar_lote(con, l, cfg, pred=None):
    """pred: (pct, pct20, pct80) do modelo para este lote, se houver modelo treinado."""
    fora = "VIT" not in (l["local_fisico"] or "").upper()
    faixa = None
    if pred:
        pct, n, base = pred[0], None, "modelo"
        faixa = ((l["valor_ref"] or 0) * pred[1], (l["valor_ref"] or 0) * pred[2])
    else:
        pct, n, base = pct_tipico(con, l)
    if not pct:
        previsto = None
    elif l["valor_final"] is not None:  # ja leiloado: mostra so a previsao, sem misturar com o lance final
        previsto = (l["valor_ref"] or 0) * pct
    else:
        previsto = max((l["valor_ref"] or 0) * pct, l["lance_atual"] or 0)
    cat = categoria_lote(l)
    mkt = mercado.preco(con, l["marca"], l["modelo"], l["ano"])
    revenda = mkt["mediana"] * cfg["fator_sobre_anuncio"].get(cat, 0.8) if mkt and mkt["mediana"] else 0
    d = {"fipe": l["valor_ref"] or 0, "categoria": cat, "revenda": revenda,
         "carro": (l["tipo_veiculo"] or "Motos") != "Motos",
         "lance": previsto or l["lance_atual"] or 0,
         "taxas": cfg["taxas_padrao"], "documentacao": cfg["documentacao_padrao"],
         "frete": cfg["frete_outro_patio"] if fora else cfg["frete_local"]}
    return d, analisar(d, cfg), fora, {"previsto": previsto, "n": n, "base": base, "mkt": mkt,
                                       "faixa": faixa, "pct": pct, "cego": bool(pred and len(pred) > 3 and pred[3]),
                                       "certeza": modelo.certeza(l) if pred else None}


@app.route("/sugestoes")
def sugestoes():
    cfg = carregar()
    tipo = request.args.get("tipo", "Motos")
    patio = request.args.get("patio", "")
    with conectar() as con:
        tipos = [r[0] for r in con.execute("""SELECT tipo_veiculo, COUNT(*) FROM lotes_leilao WHERE data_leilao>=?
                    AND tipo_veiculo IS NOT NULL AND COALESCE(fora_regiao,0)=0 GROUP BY tipo_veiculo
                    ORDER BY tipo_veiculo<>'Motos', COUNT(*) DESC""", (hoje(),))]
        filtro, args = ("", [hoje()]) if tipo == "todos" else (" AND tipo_veiculo=?", [hoje(), tipo])
        filtro += " AND COALESCE(fora_regiao,0)=0"
        if patio:
            filtro += " AND patio_leilao=?"
            args.append(patio)
        patios = [r[0] for r in con.execute("""SELECT patio_leilao FROM lotes_leilao WHERE data_leilao>=?
                    AND valor_final IS NULL AND patio_leilao IS NOT NULL AND COALESCE(fora_regiao,0)=0
                    GROUP BY 1 ORDER BY COUNT(*) DESC""", (hoje(),))]
        lotes = con.execute("SELECT * FROM lotes_leilao WHERE data_leilao>=? AND valor_final IS NULL" + filtro
                            + " ORDER BY data_leilao, ln",
                            args).fetchall()
        ult = con.execute("SELECT MAX(atualizado_em) FROM lotes_leilao").fetchone()[0]
        itens = []
        preds = modelo.prever(lotes)
        for l in lotes:
            d, r, fora, tip = analisar_lote(con, l, cfg, preds.get(l["ln"]))
            itens.append({"l": l, "d": d, "r": r, "fora": fora, "tip": tip,
                          "folga": r["lance_max"] - (tip["previsto"] or l["lance_atual"] or 0)})
    itens.sort(key=lambda x: (x["l"]["data_leilao"], x["l"]["patio_leilao"] or "", -x["folga"]))
    return render_template("sugestoes.html", itens=itens, ult=ult, cfg=cfg, categorias=CATEGORIAS,
                           tipos=tipos, tipo=tipo, patios=patios, patio=patio)


CAMPOS_FICHA = [("lote_no_leilao", "Lote no leilão"), ("ln", "Código"), ("descricao", "Descrição"),
                ("versao", "Versão"), ("ano_fab", "Fabricação"), ("ano", "Modelo"), ("marca", "Marca"),
                ("modelo", "Modelo (nome)"), ("tipo_veiculo", "Categoria"), ("valor_ref", "FIPE / ref."),
                ("tipo_documento", "Tipo de documento"), ("dano", "Tipo de monta"), ("tipo_chassi", "Tipo de chassi"),
                ("blindado", "Blindado"), ("categoria", "Condição"), ("condicao", "Condição func."),
                ("chassi", "Chassi"), ("chave", "Chave"), ("final_placa", "Final da placa"), ("km", "Km"),
                ("combustivel", "Combustível"), ("motor", "Motor"), ("cor", "Cor"), ("patio", "Pátio"),
                ("local_fisico", "Local físico"), ("comitente", "Comitente"), ("vendedor", "Vendedor"),
                ("obs", "Complemento"), ("data_leilao", "Data do leilão"), ("lance_atual", "Lance atual"),
                ("valor_final", "Valor final"), ("status_final", "Resultado")]


@app.route("/veiculos")
def veiculos():
    a = request.args
    where, args = ["1=1" if a.get("regiao") == "brasil" else SO_REGIAO], []
    if a.get("q"):
        where.append("(descricao LIKE ? OR versao LIKE ? OR chassi LIKE ? OR CAST(ln AS TEXT)=?)")
        args += [f"%{a['q']}%"] * 3 + [a["q"]]
    for campo, col in (("tipo", "tipo_veiculo"), ("data", "data_leilao"), ("cat", "categoria")):
        if a.get(campo):
            where.append(f"{col}=?")
            args.append(a[campo])
    situacao = a.get("sit", "")
    if situacao == "vendido":
        where.append("vendido=1")
    elif situacao == "nao":
        where.append("vendido=0")
    elif situacao == "aberto":
        where.append("valor_final IS NULL")
    ordens = {"data": "data_leilao DESC, lote_no_leilao, ln", "final": "valor_final DESC NULLS LAST",
              "ref": "valor_ref DESC NULLS LAST", "pct": "valor_final / NULLIF(valor_ref,0) DESC NULLS LAST", "nome": "descricao"}
    ordem = ordens.get(a.get("ord"), ordens["data"])
    pagina = max(int(a.get("p", 1) or 1), 1)
    with conectar() as con:
        filtro = " AND ".join(where)
        total, soma_final, n_final = con.execute(
            f"SELECT COUNT(*), SUM(valor_final), COUNT(valor_final) FROM lotes_leilao WHERE {filtro}", args).fetchone()
        lotes = con.execute(f"SELECT * FROM lotes_leilao WHERE {filtro} ORDER BY {ordem} LIMIT 50 OFFSET ?",
                            args + [(pagina - 1) * 50]).fetchall()
        opcoes = {
            "tipo": [r[0] for r in con.execute("SELECT DISTINCT tipo_veiculo FROM lotes_leilao WHERE tipo_veiculo IS NOT NULL ORDER BY 1")],
            "data": [r[0] for r in con.execute("SELECT DISTINCT data_leilao FROM lotes_leilao WHERE "
                                               + where[0] + " ORDER BY 1 DESC")],
            "cat": [r[0] for r in con.execute("SELECT DISTINCT categoria FROM lotes_leilao WHERE categoria IS NOT NULL ORDER BY 1")],
        }
        miniaturas = {r[0]: r[1] for r in con.execute(
            "SELECT ln, arquivo FROM fotos WHERE seq=1 AND arquivo IS NOT NULL AND ln IN (%s)"
            % ",".join(str(l["ln"]) for l in lotes) if lotes else "SELECT 1, 1 WHERE 1=0")}
    return render_template("veiculos.html", lotes=lotes, total=total, pagina=pagina, a=a, opcoes=opcoes,
                           paginas=(total + 49) // 50, miniaturas=miniaturas,
                           media_final=(soma_final / n_final) if n_final else None, n_final=n_final)


@app.route("/lotes/<int:ln>")
def ficha_lote(ln):
    import json as _json
    with conectar() as con:
        l = con.execute("SELECT * FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()
        if not l:
            return redirect(url_for("sugestoes"))
        fotos = con.execute("SELECT * FROM fotos WHERE ln=? ORDER BY seq", (ln,)).fetchall()
        lances = con.execute("SELECT ts, lance FROM lances_hist WHERE ln=? ORDER BY ts", (ln,)).fetchall()
        d, r, fora, tip = analisar_lote(con, l, carregar(), modelo.prever([l]).get(l["ln"]))
        fav = con.execute("SELECT 1 FROM favoritos WHERE ln=? AND usuario_id=?", (ln, uid())).fetchone() is not None
    campos = []
    for k, nome in CAMPOS_FICHA:
        v = l[k]
        if v in (None, ""):
            continue
        if k == "blindado":
            v = "Sim" if v else "Não"
        elif k in ("valor_ref", "lance_atual", "valor_final"):
            v = brl(v)
        elif k == "km":
            v = f"{v:,.0f}".replace(",", ".")
        campos.append((nome, v))
    extras = {}
    for col in ("bruto_detalhe", "bruto_lista"):
        try:
            extras.update({k: v for k, v in _json.loads(l[col] or "{}").items() if v not in (None, "", 0, [])})
        except ValueError:
            pass
    return render_template("lote.html", l=l, campos=campos, fotos=fotos, lances=lances,
                           extras=sorted(extras.items()), an={"d": d, "r": r, "fora": fora, "tip": tip},
                           categorias=CATEGORIAS, fav=fav)


@app.route("/fotos/<path:arq>")
def foto(arq):
    from flask import send_from_directory
    pasta = Path(__file__).parent / "fotos"
    if not (pasta / arq).exists():  # site online (fotos nao vao pro GitHub): abre direto da Copart
        with conectar() as con:
            r = con.execute("SELECT url_hd, url_vga FROM fotos WHERE arquivo=?", (arq,)).fetchone()
        if r and (r[0] or r[1]):
            return redirect(r[0] or r[1])
    return send_from_directory(pasta, arq)


@app.route("/historico")
def historico():
    with conectar() as con:
        lotes = con.execute("""SELECT * FROM lotes_leilao WHERE valor_final IS NOT NULL AND COALESCE(fora_regiao,0)=0
                               ORDER BY data_leilao DESC, ln""").fetchall()
        resumo = con.execute("""SELECT marca || ' ' || modelo AS moto, COUNT(*) n,
                                  AVG(valor_final) media, AVG(valor_final / NULLIF(valor_ref,0)) pct
                                FROM lotes_leilao WHERE vendido = 1 AND valor_final > 0 AND COALESCE(fora_regiao,0)=0
                                GROUP BY moto ORDER BY n DESC""").fetchall()
    return render_template("historico.html", lotes=lotes, resumo=resumo)


@app.route("/lote")
def lote_link():
    """Cola o link ou o codigo de um lote de qualquer patio: grava no banco e abre a ficha com a previsao.
    Com ?calc=1 abre direto na calculadora."""
    import re
    m = re.search(r"(\d{5,})", request.args.get("l", ""))
    ln = int(m.group(1)) if m else None
    if ONLINE and ln:  # online nao da para buscar na Copart: so abre se ja estiver no banco
        with conectar() as con:
            tem = con.execute("SELECT 1 FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()
        if tem and not request.args.get("calc"):
            return redirect(url_for("ficha_lote", ln=ln))
        if not tem:
            return render_template("so_leitura.html", msg=f"O lote {ln} ainda não está no banco. "
                                   "Importe pelo PC; ele aparece aqui depois do próximo backup."), 404
    import copart
    if not ln:
        return redirect(url_for("sugestoes"))
    if request.args.get("calc"):
        with conectar() as con:
            l = con.execute("SELECT * FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()
        if l:
            cfg = carregar()
            with conectar() as con:
                d, r, fora, tip = analisar_lote(con, l, cfg, modelo.prever([l]).get(ln))
            q = {"fipe": f"{l['valor_ref'] or 0:.2f}".replace(".", ","),
                 "lance": f"{tip['previsto'] or l['lance_atual'] or 0:.2f}".replace(".", ","),
                 "descricao": nome_bonito(l["descricao"]), "ano": l["ano"] or "", "lote": ln,
                 "categoria": d["categoria"], "frete": d["frete"]}
            return redirect(url_for("calculadora", **q))
    try:
        det = copart.importar_lote(ln)
    except Exception as e:
        return render_template("sugestoes.html", itens=[], ult=None, cfg=carregar(), categorias=CATEGORIAS,
                               tipos=[], tipo="", erro=f"Não consegui abrir o lote {ln}: {e}")
    if not det:
        return render_template("sugestoes.html", itens=[], ult=None, cfg=carregar(), categorias=CATEGORIAS,
                               tipos=[], tipo="", erro=f"Lote {ln} não encontrado na Copart (pode já ter sido vendido).")
    return redirect(url_for("ficha_lote", ln=ln))


# ---------------- Analise ----------------
def _norm_txt(v):
    """'MÉDIA MONTA' / 'Média Monta' -> 'Média monta' (agrupa variacoes de caixa)."""
    if not v:
        return "Não informado"
    s = " ".join(str(v).split()).lower()
    return s[:1].upper() + s[1:]


@app.route("/analise")
def analise():
    return render_template("analise.html", regiao="brasil" if request.args.get("regiao") == "brasil" else "")


@app.route("/api/analise")
def api_analise():
    """Todos os lotes do banco, limpos, para a analise no navegador."""
    with conectar() as con:
        rows = con.execute("""SELECT ln, data_leilao, tipo_veiculo, marca, modelo, versao, ano, categoria, dano,
                                     condicao, combustivel, tipo_documento, comitente, local_fisico, chave,
                                     valor_ref, valor_final, vendido, lance_atual, lote_no_leilao, foto, patio_leilao
                              FROM lotes_leilao WHERE """ + ("1=1" if request.args.get("regiao") == "brasil"
                                                            else SO_REGIAO)).fetchall()
    ano_atual = date.today().year
    out = []
    for r in rows:
        ref, fin = r["valor_ref"] or 0, r["valor_final"]
        vend = r["vendido"]
        pct = fin / ref if (vend == 1 and fin and ref) else None
        if pct is not None and not (0.03 < pct < 1.2):
            pct = None  # valor claramente errado
        try:
            ano = int(r["ano"])
        except (TypeError, ValueError):
            ano = None
        situ = "Vendido" if vend == 1 else "Não vendido" if vend == 0 else (
            "Aguardando" if (r["data_leilao"] or "") >= hoje() else "Sem resultado")
        out.append({
            "ln": r["ln"], "data": r["data_leilao"], "tipo": r["tipo_veiculo"] or "Sem tipo",
            "marca": nome_bonito(r["marca"]) or "Sem marca",
            "modelo": nome_bonito(f"{r['marca'] or ''} {r['modelo'] or ''}") or "Sem modelo",
            "versao": r["versao"] or "", "ano": ano, "idade": (ano_atual - ano) if ano else None,
            "cat": _norm_txt(r["categoria"]), "dano": _norm_txt(r["dano"]), "cond": _norm_txt(r["condicao"]),
            "comb": _norm_txt(r["combustivel"]), "doc": _norm_txt(r["tipo_documento"]),
            "comit": nome_bonito(r["comitente"]) or "Não informado",
            "local": "Vitória de Santo Antão" if "VIT" in (r["local_fisico"] or "").upper() else (
                nome_bonito(r["local_fisico"]) or "Não informado"),
            "chave": r["chave"] or "Não informado", "fipe": ref or None, "final": fin if vend == 1 else None,
            "ultimo": fin if vend == 0 else None, "lance": r["lance_atual"] or None, "situ": situ, "pct": pct,
            "lote": r["lote_no_leilao"], "foto": r["foto"],
            "pleilao": nome_bonito(r["patio_leilao"]) or "Avulso",
        })
    return jsonify(out)


# ---------------- Modelo de previsao ----------------
@app.route("/modelo")
def pagina_modelo():
    ativo = modelo.escopo_ativo()
    escopo = request.args.get("escopo") if request.args.get("escopo") in modelo.ESCOPOS else ativo
    pront = modelo.prontidao(escopo)
    met = modelo.metricas(escopo)
    mets = {e: modelo.metricas(e) for e in modelo.ESCOPOS}
    exemplos = []
    if met and modelo.disponivel():
        with conectar() as con:
            prox = con.execute("""SELECT * FROM lotes_leilao WHERE data_leilao>=? AND valor_ref>0
                                  AND valor_final IS NULL AND COALESCE(fora_regiao,0)=0
                                  ORDER BY data_leilao, lote_no_leilao LIMIT 150""", (hoje(),)).fetchall()
        preds = modelo.prever(prox, escopo)
        for l in prox:
            p = preds.get(l["ln"])
            if p:
                exemplos.append({"l": l, "pct": p[0], "valor": p[0] * l["valor_ref"], "cert": modelo.certeza(l, escopo),
                                 "lo": p[1] * l["valor_ref"], "hi": p[2] * l["valor_ref"]})
    return render_template("modelo.html", p=pront, met=met, ok=modelo.disponivel(), exemplos=exemplos,
                           metas={"minima": modelo.META_MINIMA, "boa": modelo.META_BOA,
                                  "segmento": modelo.META_SEGMENTO}, erro=request.args.get("erro"),
                           desatualizado=modelo.precisa_treinar(escopo), escopo=escopo, ativo=ativo,
                           escopos=modelo.ESCOPOS, mets=mets)


@app.route("/modelo/treinar", methods=["POST"])
def modelo_treinar():
    escopo = request.form.get("escopo", "vitoria")
    volta = escopo if escopo in modelo.ESCOPOS else modelo.escopo_ativo()
    if not modelo.disponivel():
        return redirect(url_for("pagina_modelo", escopo=volta,
                                erro="Falta instalar o scikit-learn. Feche e abra o iniciar.bat."))
    modelo.iniciar_treino(list(modelo.ESCOPOS) if escopo == "ambos" else [volta])
    return redirect(url_for("pagina_modelo", escopo=volta))


@app.route("/api/modelo/progresso")
def modelo_progresso():
    import time
    p = dict(modelo.PROGRESSO)
    fim = p["fim"] or time.time()
    p["decorrido"] = round(fim - p["inicio"], 1) if p["inicio"] else 0
    p["pct"] = p["feito"] / p["total"] if p["total"] else 0
    # estimativa do que falta pelo ritmo ate agora
    p["falta"] = round(p["decorrido"] / p["pct"] * (1 - p["pct"]), 0) if p["rodando"] and p["pct"] > 0.03 else None
    p["nome"] = modelo.ESCOPOS.get(p["escopo"], "")
    return jsonify(p)


@app.route("/modelo/usar", methods=["POST"])
def modelo_usar():
    import config
    e = request.form.get("escopo")
    if e in modelo.ESCOPOS:
        config.salvar({"modelo_escopo": e})
    return redirect(url_for("pagina_modelo", escopo=e))


# ---------------- Favoritos ----------------
@app.route("/favoritos")
def favoritos():
    import central
    cfg = carregar()
    with conectar() as con:
        favs = con.execute("""SELECT f.*, l.descricao, l.versao, l.valor_ref, l.lance_atual, l.data_leilao, l.foto,
                                     l.local_fisico, l.patio_leilao, l.valor_final, l.vendido, l.lote_no_leilao
                              FROM favoritos f LEFT JOIN lotes_leilao l ON l.ln = f.ln
                              WHERE f.usuario_id=? ORDER BY f.criado_em DESC""", (uid(),)).fetchall()
    tok = cfg.get("central_token") or ""
    return render_template("favoritos.html", favs=favs, cfg=cfg, configurada=central.configurada(cfg),
                           token_mascara=(tok[:4] + "…" + tok[-4:]) if len(tok) > 10 else "",
                           msg=request.args.get("msg"), erro=request.args.get("erro"))


@app.route("/favoritos/adicionar", methods=["POST"])
def favorito_adicionar():
    import copart
    ln = copart.num_lote(request.form.get("l", ""))
    if not ln:
        return redirect(url_for("favoritos", erro="Cole o link ou o código do lote."))
    with conectar() as con:
        tem = con.execute("SELECT 1 FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()
    if not tem and ONLINE:  # online nao tem navegador: o robo do PC busca os dados na proxima rodada
        pass
    elif not tem:  # lote que nao esta no banco: busca na Copart
        try:
            if not copart.importar_lote(ln):
                return redirect(url_for("favoritos", erro=f"Lote {ln} não encontrado na Copart."))
        except Exception as e:
            return redirect(url_for("favoritos", erro=f"Não consegui buscar o lote {ln}: {e}"))
    with conectar() as con:
        con.execute("""INSERT INTO favoritos (usuario_id, ln, criado_em, nota) VALUES (?,?,?,?)
                       ON CONFLICT (usuario_id, ln) DO NOTHING""",
                    (uid(), ln, date.today().isoformat(), request.form.get("nota") or None))
    volta = request.form.get("volta")
    return redirect(volta if volta and volta.startswith("/") else url_for("favoritos", msg=f"Lote {ln} nos favoritos."))


@app.route("/favoritos/<int:ln>/remover", methods=["POST"])
def favorito_remover(ln):
    with conectar() as con:
        con.execute("DELETE FROM favoritos WHERE ln=? AND usuario_id=?", (ln, uid()))
    volta = request.form.get("volta")
    return redirect(volta if volta and volta.startswith("/") else url_for("favoritos"))


@app.route("/favoritos/central", methods=["POST"])
def favoritos_central():
    from config import salvar
    url = (request.form.get("central_url") or "").strip().rstrip("/")
    tok = (request.form.get("central_token") or "").strip()
    novo = {"central_url": url}
    if tok:  # vazio = mantem o token atual
        novo["central_token"] = tok
    if url and not url.startswith(("https://", "http://")):
        return redirect(url_for("favoritos", erro="O endereço precisa começar com https://"))
    salvar(novo)
    return redirect(url_for("favoritos", msg="Central salva."))


@app.route("/favoritos/testar", methods=["POST"])
def favoritos_testar():
    import central
    try:
        bot = central.chamar("getMe")
        central.notificar("✅ *Arremate conectado.* Você vai receber aqui quando um favorito entrar em leilão.",
                          prioridade="low")
    except Exception as e:
        return redirect(url_for("favoritos", erro=f"Falhou: {e}"))
    return redirect(url_for("favoritos", msg=f"Mensagem de teste enviada pelo bot {bot.get('name', '')}."))


@app.route("/favoritos/conferir", methods=["POST"])
def favoritos_conferir():
    import copart
    try:
        copart.iniciar()
        with copart.navegador(perfil=copart.PERFIL_SITE) as page:
            copart.verificar_favoritos(page)
    except Exception as e:
        return redirect(url_for("favoritos", erro=f"Não consegui conferir: {e}"))
    return redirect(url_for("favoritos", msg="Favoritos conferidos agora."))


# ---------------- Desenhos nas fotos ----------------
@app.route("/api/anotacoes/<int:ln>")
def api_anotacoes(ln):
    import json as _json
    with conectar() as con:
        rows = con.execute("SELECT seq, dados FROM anotacoes WHERE ln=? AND usuario_id=?", (ln, uid())).fetchall()
    return jsonify({str(r["seq"]): _json.loads(r["dados"]) for r in rows})


@app.route("/api/anotacoes/<int:ln>/<int:seq>", methods=["POST"])
def api_anotacoes_salvar(ln, seq):
    import json as _json
    tracos = request.get_json(silent=True)
    if not isinstance(tracos, list) or len(_json.dumps(tracos)) > 2_000_000:
        return jsonify({"ok": False, "erro": "desenho inválido"}), 400
    with conectar() as con:
        if tracos:
            con.execute("""INSERT INTO anotacoes (usuario_id, ln, seq, dados, atualizado_em) VALUES (?,?,?,?,?)
                           ON CONFLICT (usuario_id, ln, seq)
                           DO UPDATE SET dados=excluded.dados, atualizado_em=excluded.atualizado_em""",
                        (uid(), ln, seq, _json.dumps(tracos), date.today().isoformat()))
        else:
            con.execute("DELETE FROM anotacoes WHERE ln=? AND seq=? AND usuario_id=?", (ln, seq, uid()))
    return jsonify({"ok": True})


# ---------------- Manutencao (troca de oleo etc.) ----------------
# intervalo sugerido: (km moto, km carro, meses). Sao so sugestoes; o valor vai editavel no formulario.
SERVICOS = {
    "Troca de óleo": (1500, 10000, 6), "Filtro de óleo": (3000, 10000, 12), "Filtro de ar": (6000, 15000, 12),
    "Lubrificar corrente": (500, None, None), "Relação (corrente, coroa e pinhão)": (15000, None, None),
    "Pastilhas de freio": (8000, 20000, None), "Fluido de freio": (None, 20000, 24), "Velas": (8000, 30000, None),
    "Pneu dianteiro": (15000, 40000, None), "Pneu traseiro": (10000, 40000, None),
    "Correia dentada": (None, 50000, 48), "Fluido de arrefecimento": (None, 40000, 24),
    "Bateria": (None, None, 24), "Revisão geral": (5000, 10000, 12),
}
app.jinja_env.globals["SERVICOS"] = SERVICOS


def eh_carro(con, m):
    if m["lote"]:
        l = con.execute("SELECT tipo_veiculo FROM lotes_leilao WHERE ln=?", (m["lote"],)).fetchone()
        if l and l["tipo_veiculo"]:
            return l["tipo_veiculo"] != "Motos"
    return False


def situacao_manutencao(con, m):
    """Ultimo registro de cada servico, km atual e quanto falta para a proxima troca."""
    regs = con.execute("SELECT * FROM manutencoes WHERE moto_id=? ORDER BY data DESC NULLS LAST, km DESC NULLS LAST, id DESC",
                       (m["id"],)).fetchall()
    km_atual = max([m["km_atual"] or 0] + [r["km"] or 0 for r in regs]) or None
    vistos, itens = set(), []
    for r in regs:
        if r["servico"] in vistos:
            continue
        vistos.add(r["servico"])
        falta_km = (r["proxima_km"] - km_atual) if (r["proxima_km"] and km_atual is not None) else None
        falta_dias = (date.fromisoformat(r["proxima_data"]) - date.today()).days if r["proxima_data"] else None
        intervalo = (r["proxima_km"] - r["km"]) if (r["proxima_km"] and r["km"] is not None) else None
        if (falta_km is not None and falta_km <= 0) or (falta_dias is not None and falta_dias <= 0):
            status = "vencida"
        elif (falta_km is not None and falta_km <= max(300, (intervalo or 0) * 0.15)) or \
                (falta_dias is not None and falta_dias <= 20):
            status = "perto"
        elif falta_km is None and falta_dias is None:
            status = "sem"
        else:
            status = "ok"
        itens.append({"r": r, "falta_km": falta_km, "falta_dias": falta_dias, "status": status})
    ordem = {"vencida": 0, "perto": 1, "ok": 2, "sem": 3}
    itens.sort(key=lambda x: (ordem[x["status"]], x["falta_km"] if x["falta_km"] is not None else 1e9))
    return {"km_atual": km_atual, "itens": itens, "historico": regs}


def _salvar_manutencao(con, mid, f, existente=None):
    """Cria ou atualiza um registro de manutencao (e o gasto ligado a ele).
    Na edicao, campo deixado em branco mantem o valor que ja estava salvo."""
    from dateutil_relativa import somar_meses
    e = dict(existente) if existente else {}

    def campo(nome, conv=str):
        v = (f.get(nome) or "").strip()
        if not v:
            return e.get(nome)
        try:
            return conv(v)
        except ValueError:
            return e.get(nome)

    inteiro = lambda v: int(str(v).replace(".", "").replace(",", ""))
    if f.get("servico") == "Outro":
        servico = (f.get("servico_outro") or "").strip() or e.get("servico")
    else:
        servico = f.get("servico") or e.get("servico")
    data = campo("data") or hoje()
    km = campo("km", inteiro)
    intervalo = campo("intervalo", inteiro)
    if intervalo is None and existente is not None:
        intervalo = e.get("intervalo_km")
    meses = campo("meses", inteiro)
    obs = campo("obs")
    valor = parse_br(f.get("valor")) if (f.get("valor") or "").strip() else e.get("valor")
    proxima_km = km + intervalo if (km is not None and intervalo) else None
    proxima_data = somar_meses(data, meses) if meses else None
    if not meses and e.get("proxima_data") and data == e.get("data"):
        proxima_data = e["proxima_data"]  # prazo antigo sem meses guardados: mantem
    gasto_id = e.get("gasto_id")
    desc = f"{servico}" + (f" ({km:,} km)".replace(",", ".") if km is not None else "")
    if valor:
        if gasto_id and con.execute("SELECT 1 FROM gastos WHERE id=?", (gasto_id,)).fetchone():
            con.execute("UPDATE gastos SET moto_id=?, data=?, descricao=?, valor=? WHERE id=?",
                        (mid, data, desc, valor, gasto_id))
        else:
            gasto_id = con.execute("INSERT INTO gastos (moto_id, data, tipo, descricao, valor) VALUES (?,?,?,?,?)",
                                   (mid, data, "Manutenção", desc, valor)).lastrowid
    campos = (mid, servico, data, km, proxima_km, proxima_data, valor, gasto_id, obs, intervalo, meses)
    if existente:
        con.execute("""UPDATE manutencoes SET moto_id=?, servico=?, data=?, km=?, proxima_km=?, proxima_data=?,
                       valor=?, gasto_id=?, obs=?, intervalo_km=?, meses=? WHERE id=?""", campos + (e["id"],))
    else:
        con.execute("""INSERT INTO manutencoes (moto_id, servico, data, km, proxima_km, proxima_data, valor, gasto_id,
                       obs, intervalo_km, meses) VALUES (?,?,?,?,?,?,?,?,?,?,?)""", campos)
    if km is not None:  # o km do veiculo nunca volta para tras
        con.execute("UPDATE motos SET km_atual=CASE WHEN COALESCE(km_atual,0) > ? THEN km_atual ELSE ? END WHERE id=?", (km, km, mid))


@app.route("/motos/<int:mid>/manutencao", methods=["POST"])
def manutencao_nova(mid):
    if not (request.form.get("servico") and (request.form.get("servico") != "Outro" or request.form.get("servico_outro"))):
        return redirect(url_for("moto", mid=mid, erro="Escolha o serviço.") + "#manutencao")
    with conectar() as con:
        _salvar_manutencao(con, mid, request.form)
    return redirect(url_for("moto", mid=mid) + "#manutencao")


@app.route("/manutencoes/<int:id>/editar", methods=["GET", "POST"])
def manutencao_editar(id):
    with conectar() as con:
        r = con.execute("SELECT * FROM manutencoes WHERE id=?", (id,)).fetchone()
        if not r:
            return redirect(url_for("painel"))
        if request.method == "POST":
            _salvar_manutencao(con, r["moto_id"], request.form, existente=r)
            return redirect(url_for("moto", mid=r["moto_id"]) + "#manutencao")
        m = con.execute("SELECT * FROM motos WHERE id=?", (r["moto_id"],)).fetchone()
    return render_template("manutencao_editar.html", r=r, m=m)


@app.route("/manutencoes/<int:id>/remover", methods=["POST"])
def manutencao_remover(id):
    with conectar() as con:
        r = con.execute("SELECT * FROM manutencoes WHERE id=?", (id,)).fetchone()
        if not r:
            return redirect(url_for("painel"))
        if r["gasto_id"] and request.form.get("com_gasto"):
            con.execute("DELETE FROM gastos WHERE id=?", (r["gasto_id"],))
        con.execute("DELETE FROM manutencoes WHERE id=?", (id,))
    return redirect(url_for("moto", mid=r["moto_id"]) + "#manutencao")


@app.route("/motos/<int:mid>/km", methods=["POST"])
def moto_km(mid):
    km = request.form.get("km_atual", type=int)
    with conectar() as con:
        con.execute("UPDATE motos SET km_atual=? WHERE id=?", (km, mid))
    return redirect(url_for("moto", mid=mid) + "#manutencao")


# ---- FIPE (o navegador pede, o servidor busca e guarda em cache) ----
def _fipe(fn, *a):
    try:
        return jsonify(fn(*a))
    except Exception as e:  # sem internet, limite da API etc.
        return jsonify({"erro": str(e)}), 502


@app.route("/api/fipe/marcas")
def api_marcas():
    return _fipe(fipe.marcas)


@app.route("/api/fipe/<marca>/modelos")
def api_modelos(marca):
    return _fipe(fipe.modelos, marca)


@app.route("/api/fipe/<marca>/<modelo>/anos")
def api_anos(marca, modelo):
    return _fipe(fipe.anos, marca, modelo)


@app.route("/api/fipe/<marca>/<modelo>/<ano>")
def api_valor(marca, modelo, ano):
    return _fipe(fipe.valor, marca, modelo, ano)


if __name__ == "__main__":
    iniciar()
    # modelo salvo com uma versao antiga das variaveis: treina de novo sozinho em segundo plano
    try:
        velhos = [e for e in modelo.ESCOPOS if modelo.disponivel() and modelo.precisa_treinar(e)]
        if velhos:
            print("Modelo de previsão desatualizado: treinando de novo em segundo plano (veja em Previsão)…")
            modelo.iniciar_treino(velhos)
    except Exception as e:
        print("Não consegui treinar o modelo:", e)
    # host 0.0.0.0 = acessivel pelo celular na mesma Wi-Fi
    app.run(host="0.0.0.0", port=5000, debug=False)
