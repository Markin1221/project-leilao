"""Robo da Copart.

  python copart.py atualizar        -> puxa as motos dos proximos leiloes do patio e manda alertas
  python copart.py ao-vivo          -> acompanha o leilao de hoje e grava o valor final de cada moto
  python copart.py resultados       -> pega o valor de venda dos lotes de leiloes que ja passaram
  python copart.py lote 1157763     -> mostra o detalhe de um lote (aceita o link tambem)
  python copart.py login            -> abre o navegador do robo pra voce logar na Copart

Usa a API publica do proprio site, de dentro de um navegador (Playwright),
devagar e so do seu patio.
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from config import carregar
from db import conectar, iniciar

PERFIL = Path(__file__).parent / "perfil_copart"
PERFIL_SITE = Path(__file__).parent / "perfil_site"  # usado pelo site, para nao travar com o robo
PERFIL_ATUALIZAR = Path(__file__).parent / "perfil_atualizar"  # atualizar/resultados rodam junto com o ao vivo

# console/log do Windows: nao quebrar com acento ou emoji
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
SITE = "https://www.copart.com.br/"

JS_BUSCA = """async ({aid, pagina}) => {
  const p = new URLSearchParams({'query':'*','filter[MISC]':'auction_id:' + aid,
    'sort':'auction_date_utc asc,brazil_default_sort asc','page':String(pagina),'size':'100',
    'start':String(pagina*100),'defaultSort':'true','showUpComing':'true'});
  const r = await fetch('/public/lots/search', {method:'POST', signal: AbortSignal.timeout(30000),
    headers:{'Content-Type':'application/x-www-form-urlencoded'}, body:p});
  return await r.text();
}"""

JS_GET = "async (u) => (await fetch(u, {signal: AbortSignal.timeout(30000)})).text()"


class Bloqueado(Exception):
    """A Copart devolveu uma pagina (HTML) em vez de dados: protecao anti-robo."""


LOG = Path(__file__).parent / "robo.log"


def log(*a):
    linha = " ".join([datetime.now().strftime("%H:%M:%S")] + [str(x) for x in a])
    print(linha, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(linha + "\n")
    except OSError:
        pass


def nao_dormir(ligar=True):
    """Impede o Windows de suspender enquanto o robo roda."""
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if ligar else 0))
    except Exception:
        pass


@contextmanager
def navegador(visivel=None, perfil=None):
    from playwright.sync_api import sync_playwright
    cfg = carregar()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(perfil or PERFIL), headless=not (visivel if visivel is not None else cfg["navegador_visivel"]),
            locale="pt-BR", viewport={"width": 1280, "height": 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(SITE, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3000)
        try:
            yield page
        finally:
            ctx.close()


def _avaliar(page, js, arg, tentativas=3):
    """Roda um fetch no site e devolve o JSON. Se vier HTML (anti-robo), recarrega o site e tenta de novo."""
    for i in range(tentativas):
        txt = page.evaluate(js, arg)
        try:
            return json.loads(txt)
        except (TypeError, ValueError):
            if i == tentativas - 1:
                raise Bloqueado("a Copart devolveu uma página em vez dos dados (proteção anti-robô)") from None
            log(f"  Copart pediu verificação; recarregando o site e tentando de novo ({i + 1}/{tentativas - 1})…")
            try:
                page.goto(SITE, wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            page.wait_for_timeout(8000 * (i + 1))


def get_json(page, url):
    return _avaliar(page, JS_GET, url)


def leiloes_do_patio(page, patio=None):
    """Leiloes do calendario. patio=None: de todos os patios."""
    j = get_json(page, "/public/data/auctionsCalendarList")
    out = []
    for s in j["data"]["saleList"]:
        if patio is not None and s.get("yardNumber") != patio:
            continue
        d = str(s["auctionDate"]["dateAsInt"])
        out.append({"aid": s["auctionNumber"], "data": f"{d[:4]}-{d[4:6]}-{d[6:]}", "nome": s.get("saleName"),
                    "patio": s.get("yardNumber"),
                    "inicio": s.get("currentSaleTimeEpoch"),
                    "itens": sum(l.get("itemCount", 0) for l in s.get("laneInfoList") or [])})
    return out


def lotes_do_leilao(page, aid):
    todos, pagina = [], 0
    while True:
        j = _avaliar(page, JS_BUSCA, {"aid": aid, "pagina": pagina})
        res = j["data"]["results"]
        todos += res["content"]
        if len(todos) >= res["totalElements"] or not res["content"]:
            return todos
        pagina += 1
        time.sleep(1.5)


def detalhe(page, ln):
    j = get_json(page, f"/public/data/lotdetails/solr/{ln}")
    return (j.get("data") or {}).get("lotDetails") or {}


def lista_de_detalhe(det):
    """Monta, a partir da ficha do lote, o mesmo formato que vem na lista do leilao."""
    return {"ln": det["ln"], "ld": f"{det.get('lcy') or ''} {det.get('mkn') or ''} {det.get('lm') or ''}".strip(),
            "mkn": det.get("mkn"), "lm": det.get("lm"), "lcy": det.get("lcy"), "manufactureYear": det.get("my"),
            "lossType": det.get("lt"), "damageClassification": det.get("dtd"), "drivabilityRating": det.get("drvr"),
            "yn": det.get("pyn") or det.get("yn"), "syn": det.get("yn"), "la": det.get("la"),
            "hb": det.get("currBid") or det.get("hb"), "sellerName": det.get("scn"), "tims": det.get("tims"),
            "vehicleType": det.get("vehTypDesc"), "aan": det.get("aan"), "fv": det.get("fv"), "td": det.get("stt"),
            "eng": det.get("egn")}


def importar_lote(ln, page=None):
    """Busca um lote qualquer (de qualquer patio) e grava no banco. Devolve o detalhe ou {}."""
    def rodar(pg):
        det = detalhe(pg, ln)
        if not det.get("ln"):
            return {}
        data = datetime.fromtimestamp(det["ad"] / 1000).date().isoformat() if det.get("ad") else date.today().isoformat()
        with conectar() as con:
            salvar_lote(con, lista_de_detalhe(det), data, None, det)
            try:
                salvar_fotos(pg, con, det["ln"], carregar()["baixar_fotos"])
            except Exception as e:
                log(f"fotos do lote {ln} falharam: {e}")
        return det
    if page is not None:
        return rodar(page)
    iniciar()
    with navegador(perfil=PERFIL_SITE) as pg:
        return rodar(pg)


def num_lote(texto):
    m = re.search(r"(\d{5,})", str(texto))
    return int(m.group(1)) if m else None


def salvar_lote(con, l, data_leilao, aid, det=None, fora=False):
    """Grava o lote. l = item da lista do leilao; det = detalhe completo (opcional).
    fora=True: lote de outro estado (so para o modelo do Brasil todo)."""
    det = det or {}
    km = det.get("orr") or l.get("orr")
    blind = det.get("armored")
    con.execute("""
        INSERT INTO lotes_leilao (ln, auction_id, data_leilao, descricao, marca, modelo, versao, ano, ano_fab, km,
            categoria, dano, condicao, local_fisico, valor_ref, lance_atual, vendedor, obs, foto, atualizado_em,
            tipo_veiculo, lote_no_leilao, chassi, tipo_documento, motor, bruto_lista, fora_regiao)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(ln) DO UPDATE SET
            valor_final=CASE WHEN excluded.data_leilao > lotes_leilao.data_leilao THEN NULL ELSE lotes_leilao.valor_final END,
            vendido=CASE WHEN excluded.data_leilao > lotes_leilao.data_leilao THEN NULL ELSE lotes_leilao.vendido END,
            status_final=CASE WHEN excluded.data_leilao > lotes_leilao.data_leilao THEN NULL ELSE lotes_leilao.status_final END,
            auction_id=COALESCE(excluded.auction_id, lotes_leilao.auction_id), data_leilao=excluded.data_leilao,
            lance_atual=excluded.lance_atual, condicao=excluded.condicao, dano=excluded.dano,
            local_fisico=excluded.local_fisico, valor_ref=excluded.valor_ref,
            versao=COALESCE(excluded.versao, lotes_leilao.versao), km=COALESCE(excluded.km, lotes_leilao.km),
            obs=COALESCE(excluded.obs, lotes_leilao.obs), tipo_veiculo=excluded.tipo_veiculo,
            lote_no_leilao=excluded.lote_no_leilao, tipo_documento=excluded.tipo_documento,
            bruto_lista=excluded.bruto_lista, atualizado_em=excluded.atualizado_em,
            fora_regiao=CASE WHEN COALESCE(lotes_leilao.fora_regiao, 0) < excluded.fora_regiao
                              THEN COALESCE(lotes_leilao.fora_regiao, 0) ELSE excluded.fora_regiao END
    """, (l["ln"], aid, data_leilao, l.get("ld"), l.get("mkn"), l.get("lm"), det.get("version"),
          l.get("lcy"), l.get("manufactureYear"), km if km else None, l.get("lossType"),
          l.get("damageClassification"), l.get("drivabilityRating"), l.get("yn"),
          float(l.get("la") or 0), float(l.get("hb") or 0), l.get("sellerName"), det.get("cmmnts"),
          l.get("tims"), datetime.now().isoformat(timespec="seconds"),
          l.get("vehicleType"), l.get("aan") or None, l.get("fv"), l.get("td"), l.get("eng") or None,
          json.dumps(l, ensure_ascii=False), int(bool(fora))))
    if l.get("syn"):
        con.execute("UPDATE lotes_leilao SET patio_leilao=? WHERE ln=?", (l["syn"], l["ln"]))
    if det.get("ln"):
        salvar_detalhe(con, l["ln"], det)


def salvar_detalhe(con, ln, det):
    blind = det.get("armored")
    if True:
        con.execute("""UPDATE lotes_leilao SET versao=?, chassi=COALESCE(?, chassi), tipo_chassi=?, tipo_documento=?,
                blindado=?, chave=?, final_placa=?, combustivel=?, cor=?, comitente=?, patio=?, condicoes_url=?,
                obs=?, bruto_detalhe=? WHERE ln=?""",
            (det.get("version"), det.get("fv"), det.get("vt"), det.get("stt"),
             None if blind is None else int(bool(blind)), {"Y": "Sim", "N": "Não"}.get(det.get("hk"), det.get("hk")),
             det.get("ldlp"), det.get("ft"), det.get("clr") or det.get("color"), det.get("scn"),
             det.get("pyn") or det.get("yn"), det.get("scl"), (det.get("cmmnts") or "").strip() or None,
             json.dumps(det, ensure_ascii=False), ln))


PASTA_FOTOS = Path(__file__).parent / "fotos"


def _baixar_foto(url, destino):
    """Baixa uma foto direto do servidor de imagens da Copart (publico)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": SITE})
    with urllib.request.urlopen(req, timeout=30) as r:
        dados = r.read()
    if len(dados) > 1000:
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(dados)


def salvar_fotos(page, con, ln, baixar=True):
    """Guarda a lista de fotos do lote e (opcional) baixa a versao media (VGA) pra pasta fotos/<lote>/,
    6 de cada vez."""
    from concurrent.futures import ThreadPoolExecutor
    j = get_json(page, f"/public/data/lotdetails/solr/lotImages/{ln}")
    lista = ((j.get("data") or {}).get("imagesList") or {})
    vga = {f["sequenceNumber"]: f["url"] for f in lista.get("FULL_IMAGE") or []}
    hd = {f["sequenceNumber"]: f["url"] for f in lista.get("HIGH_RESOLUTION_IMAGE") or []}
    seqs = sorted(set(vga) | set(hd))
    destino = {seq: PASTA_FOTOS / str(ln) / f"{seq:02d}.jpg" for seq in seqs}
    if baixar:
        faltam = [seq for seq in seqs if vga.get(seq) and not destino[seq].exists()]

        def uma(seq):
            try:
                _baixar_foto(vga[seq], destino[seq])
            except Exception:
                try:  # plano B: pelo navegador do robo
                    r = page.request.get(vga[seq], timeout=30000)
                    if r.ok:
                        destino[seq].parent.mkdir(parents=True, exist_ok=True)
                        destino[seq].write_bytes(r.body())
                except Exception as e:
                    return f"{seq}: {e}"
        if faltam:
            # o plano B usa o navegador, que nao pode ser usado de varias threads: tenta em paralelo so o download direto
            erros = []
            with ThreadPoolExecutor(6) as ex:
                for seq, ok in zip(faltam, ex.map(lambda q: _tenta_direto(vga[q], destino[q]), faltam)):
                    if not ok:
                        erros.append(seq)
            for seq in erros:
                falha = uma(seq)
                if falha:
                    log(f"    foto {ln}/{falha}")
    for seq in seqs:
        arq = f"{ln}/{seq:02d}.jpg" if destino[seq].exists() else None
        con.execute("""INSERT INTO fotos (ln, seq, url_vga, url_hd, arquivo) VALUES (?,?,?,?,?) ON CONFLICT (ln, seq)
                       DO UPDATE SET url_vga=excluded.url_vga, url_hd=excluded.url_hd, arquivo=excluded.arquivo""",
                    (ln, seq, vga.get(seq), hd.get(seq), arq))
    con.execute("UPDATE lotes_leilao SET n_fotos=? WHERE ln=?", (len(seqs), ln))


def _tenta_direto(url, destino):
    try:
        _baixar_foto(url, destino)
        return destino.exists()
    except Exception:
        return False


# ---------------- alertas ----------------
def telegram(cfg, texto):
    if not (cfg["telegram_token"] and cfg["telegram_chat_id"]):
        log("[alerta sem Telegram configurado]", texto.replace("\n", " | "))
        return
    dados = urllib.parse.urlencode({"chat_id": cfg["telegram_chat_id"], "text": texto,
                                    "disable_web_page_preview": "true"}).encode()
    url = f"https://api.telegram.org/bot{cfg['telegram_token']}/sendMessage"
    try:
        urllib.request.urlopen(url, dados, timeout=15).read()
    except Exception as e:
        log("Falha ao mandar Telegram:", e)


def bate_interesse(lote, it):
    if it.get("tipo") and it["tipo"].lower() not in (lote["tipo_veiculo"] or "").lower():
        return False
    if it.get("modelo") and it["modelo"].lower() not in (lote["descricao"] or "").lower():
        return False
    if it.get("ano_min") and int(lote["ano"] or 0) < int(it["ano_min"]):
        return False
    if it.get("lance_ate") and (lote["lance_atual"] or 0) > float(it["lance_ate"]):
        return False
    return True


def alertar(cfg):
    with conectar() as con:
        novos = con.execute("SELECT * FROM lotes_leilao WHERE alertado=0 AND data_leilao>=? AND COALESCE(fora_regiao,0)=0",
                            (date.today().isoformat(),)).fetchall()
        for l in novos:
            if any(bate_interesse(l, it) for it in cfg["interesses"]):
                fora = "" if "VIT" in (l["local_fisico"] or "").upper() else f"\n⚠️ Fica em {l['local_fisico']} (frete)"
                telegram(cfg, f"🚗 {l['descricao']} — lote {l['ln']}\nLeilão {l['data_leilao']}\n"
                              f"Ref.: R$ {l['valor_ref']:,.0f} · Lance atual: R$ {l['lance_atual']:,.0f}\n"
                              f"{l['categoria']} · {l['condicao']}{fora}\n{SITE}lot/{l['ln']}")
                con.execute("UPDATE lotes_leilao SET alertado=1 WHERE ln=?", (l["ln"],))


# ---------------- comandos ----------------
# ---------------- favoritos ----------------
def verificar_favoritos(page):
    """Para cada favorito: entrou em algum leilao (de qualquer patio)? Se sim, avisa na Central uma vez por leilao."""
    import central
    cfg = carregar()
    with conectar() as con:
        # um lote pode ser favorito de mais de uma conta: confere uma vez; a Central e do adm (conta 1)
        favs = con.execute("""SELECT ln, MAX(ultimo_leilao) AS ultimo_leilao, MAX(avisou_venda) AS avisou_venda,
                                     MAX(CASE WHEN usuario_id=1 THEN 1 ELSE 0 END) AS do_adm
                              FROM favoritos GROUP BY ln""").fetchall()
    if not favs:
        return
    log(f"Conferindo {len(favs)} favorito(s)…")
    hoje = date.today().isoformat()
    for f in favs:
        ln = f["ln"]
        time.sleep(0.8)
        try:
            det = detalhe(page, ln)
        except Exception as e:
            log(f"  favorito {ln}: erro {e}")
            continue
        agora = datetime.now().isoformat(timespec="seconds")
        if not det.get("ln"):
            with conectar() as con:
                con.execute("UPDATE favoritos SET situacao=?, ultima_verificacao=? WHERE ln=?",
                            ("Fora da Copart (vendido ou retirado)", agora, ln))
            continue
        data = datetime.fromtimestamp(det["ad"] / 1000) if det.get("ad") else None
        with conectar() as con:
            salvar_lote(con, lista_de_detalhe(det), data.date().isoformat() if data else hoje, None, det)
        nome = f"{det.get('lcy') or ''} {det.get('mkn') or ''} {det.get('version') or det.get('lm') or ''}".strip()
        link = f"{SITE}lot/{ln}"
        aviso, prioridade, situacao = None, "high", "Sem leilão marcado"
        if det.get("lotSoldFlag"):
            situacao = f"Vendido por R$ {det.get('currBid') or 0:,.0f}".replace(",", ".")
            if not f["avisou_venda"]:
                aviso, prioridade = f"⭐ *Favorito vendido*\n{nome}\nSaiu por *R$ {det.get('currBid') or 0:,.0f}*".replace(",", "."), "normal"
        elif data and data.date().isoformat() >= hoje:
            dia = data.date().isoformat()
            situacao = f"Em leilão em {data:%d/%m} às {data:%H:%M} ({det.get('yn') or '-'})"
            if f["ultimo_leilao"] != dia:
                fipe = f"R$ {det.get('la') or 0:,.0f}".replace(",", ".")
                lance = f"R$ {det.get('currBid') or 0:,.0f}".replace(",", ".")
                aviso = (f"⭐ *Favorito entrou em leilão*\n{nome}\n"
                         f"📅 {data:%d/%m} às {data:%H:%M} · leilão {det.get('yn') or '-'}\n"
                         f"📍 Guardado em {det.get('pyn') or det.get('yn') or '-'}\n"
                         f"FIPE {fipe} · lance atual {lance}")
        if aviso and not f["do_adm"]:
            aviso = None
        if aviso:
            try:
                central.notificar(aviso, [[("Abrir na Copart", link)]], prioridade, cfg, payload={"lote": ln})
                with conectar() as con:
                    if det.get("lotSoldFlag"):
                        con.execute("UPDATE favoritos SET avisou_venda=1 WHERE ln=?", (ln,))
                    else:
                        con.execute("UPDATE favoritos SET ultimo_leilao=? WHERE ln=?", (data.date().isoformat(), ln))
                log(f"  favorito {ln}: avisado ({situacao})")
            except Exception as e:
                log(f"  favorito {ln}: não consegui avisar na Central: {e}")
        with conectar() as con:
            con.execute("UPDATE favoritos SET situacao=?, ultima_verificacao=? WHERE ln=?", (situacao, agora, ln))


def atualizar():
    cfg = carregar()
    iniciar()
    corrigir_interrogacoes()
    try:
        with navegador(perfil=PERFIL_ATUALIZAR) as page:
            _atualizar(page, cfg)
    except Bloqueado as e:
        if cfg.get("navegador_visivel"):
            raise
        log(f"Bloqueado no modo invisível ({e}). Tentando de novo com o navegador visível…")
        with navegador(visivel=True, perfil=PERFIL_ATUALIZAR) as page:
            _atualizar(page, cfg)
    alertar(cfg)
    log("Pronto.")


def _atualizar(page, cfg):
    if True:
        buscar_resultados(page)
        # todos os leiloes futuros (de qualquer patio); sem repetir o mesmo leilao
        vistos, leiloes = set(), []
        for x in leiloes_do_patio(page):
            if x["data"] >= date.today().isoformat() and x["itens"] and x["aid"] not in vistos:
                vistos.add(x["aid"])
                leiloes.append(x)
        # leiloes de outros patios primeiro (sao rapidos: so os veiculos guardados aqui)
        leiloes.sort(key=lambda x: (x["patio"] in cfg["patios"], x["data"]))
        log(f"{len(leiloes)} leilão(ões) com lotes no calendário")
        local = (cfg.get("local_fisico") or "").upper()
        tipos_br = set(cfg.get("brasil_tipos") or [])
        n_brasil = 0
        for lei in leiloes:
            try:
                lotes = lotes_do_leilao(page, lei["aid"])
            except Exception as e:
                log(f"  {lei['data']} {lei['nome']}: erro {e}")
                continue
            if lei["patio"] not in cfg["patios"]:
                # leilao de outro patio: ficha completa e fotos so dos veiculos guardados no seu patio
                daqui = [l for l in lotes if local and local in (l.get("yn") or "").upper()]
                if cfg.get("brasil_todo"):
                    # os de outros estados entram so com os dados da lista (rapido), para o modelo do Brasil
                    leves = [l for l in lotes if l not in daqui and (not tipos_br or l.get("vehicleType") in tipos_br)]
                    with conectar() as con:
                        for l in leves:
                            salvar_lote(con, l, lei["data"], lei["aid"], None, fora=True)
                    n_brasil += len(leves)
                    if leves:
                        log(f"  {lei['data']} {lei['nome']}: {len(leves)} lote(s) de outros estados (Brasil)")
                lotes = daqui
                if not lotes:
                    time.sleep(1)
                    continue
            motos = sum(1 for l in lotes if l.get("vehicleType") == "Motos")
            log(f"  {lei['data']} {lei['nome']} (leilão {lei['aid']}): {len(lotes)} veículos ({motos} motos)")
            with conectar() as con:
                conhecidos = {r[0] for r in con.execute(
                    "SELECT ln FROM lotes_leilao WHERE bruto_detalhe IS NOT NULL AND n_fotos IS NOT NULL")}
            for l in lotes:
                det = None
                if l["ln"] not in conhecidos:  # detalhe e fotos so na primeira vez
                    time.sleep(0.8)
                    det = detalhe(page, l["ln"])
                with conectar() as con:
                    salvar_lote(con, l, lei["data"], lei["aid"], det)
                    if det is not None:
                        try:
                            salvar_fotos(page, con, l["ln"], cfg["baixar_fotos"])
                        except Exception as e:
                            log(f"    fotos do lote {l['ln']} falharam: {e}")
        if n_brasil:
            log(f"Brasil todo: {n_brasil} lote(s) de outros estados gravados")
        # preco de mercado (OLX-PE) das motos que vao a leilao
        with conectar() as con:
            motos = con.execute("SELECT DISTINCT marca, modelo, ano FROM lotes_leilao WHERE data_leilao>=? AND tipo_veiculo='Motos'",
                                (date.today().isoformat(),)).fetchall()
        if cfg.get("pesquisar_olx"):
            log(f"Pesquisando preço de mercado de {len(motos)} modelo(s)…")
            import mercado
            mercado.atualizar_precos(page, [tuple(m) for m in motos], log=log)
        try:
            verificar_favoritos(page)
        except Bloqueado:
            raise
        except Exception as e:
            log(f"Erro ao conferir favoritos: {e}")


def finalizar(con, page, ln, motivo, so_resolvido=False):
    det = detalhe(page, ln)
    if so_resolvido and det.get("ln") and not det.get("lotSoldFlag"):
        return False  # leilao de hoje: lote ainda nao leiloado (ou sem resultado ainda)
    if det.get("ad") and det["ad"] / 1000 > time.time() + 3600 and not det.get("lotSoldFlag"):
        # nao vendeu e ja foi remarcado para outro leilao: atualiza a data e deixa em aberto
        nova = datetime.fromtimestamp(det["ad"] / 1000).date().isoformat()
        salvar_detalhe(con, ln, det)
        con.execute("UPDATE lotes_leilao SET data_leilao=?, lance_atual=? WHERE ln=?",
                    (nova, det.get("currBid") or 0, ln))
        log(f"  lote {ln}: não vendido, remarcado para {nova}")
        return
    valor = det.get("awardedHighBid") or det.get("currBid") or det.get("hb") or None
    if not valor:
        row = con.execute("SELECT lance_atual FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()
        valor = row[0] if row else None
    if det.get("ln"):
        salvar_detalhe(con, ln, det)
    vendido = det.get("lotSoldFlag")
    if not det.get("ln"):
        # a Copart apaga a ficha publica do lote que nao foi vendido;
        # o valor guardado e o ultimo lance visto
        vendido = False
    status = {True: "Vendido", False: "Não vendido"}.get(vendido, "?")
    if vendido and str(det.get("lss") or "").upper() == "ON_APPROVAL":
        status = "Vendido, aguardando aprovação"
    con.execute("UPDATE lotes_leilao SET valor_final=?, vendido=?, status_final=?, bruto_final=? WHERE ln=?",
                (valor, None if vendido is None else int(bool(vendido)), f"{status} ({motivo})",
                 json.dumps(det, ensure_ascii=False), ln))
    log(f"  lote {ln}: {status} R$ {valor} ({motivo})")


def buscar_resultados(page=None):
    """Pega o valor de venda (currBid/lotSoldFlag) de lotes de leiloes que ja passaram
    e nao foram acompanhados ao vivo."""
    hoje = date.today().isoformat()
    agora = datetime.now()
    with conectar() as con:
        # leiloes de dias anteriores e o de hoje (no de hoje so grava quem ja tem resultado)
        lotes = [(r[0], r[1] == hoje) for r in con.execute(
            """SELECT ln, data_leilao FROM lotes_leilao WHERE valor_final IS NULL AND data_leilao <= ?""",
            (hoje,))]
    if not lotes:
        log("Nenhum lote passado sem resultado.")
        return
    log(f"Buscando resultado de {len(lotes)} lote(s)…")

    def rodar(pg):
        vendidos = pendentes = 0
        for i, (ln, de_hoje) in enumerate(lotes, 1):
            try:
                with conectar() as con:
                    if finalizar(con, pg, ln, "consulta depois do leilão", so_resolvido=de_hoje) is False:
                        pendentes += 1
                        time.sleep(1.2)
                        continue
                    vendidos += con.execute("SELECT vendido FROM lotes_leilao WHERE ln=?", (ln,)).fetchone()[0] or 0
            except Exception as e:
                log(f"  lote {ln}: erro {e}")
            time.sleep(1.2)
            if i % 50 == 0:
                log(f"  {i}/{len(lotes)}…")
        log(f"Resultados: {vendidos} vendidos de {len(lotes) - pendentes} resolvidos."
            + (f" {pendentes} do leilão de hoje ainda sem resultado." if pendentes else ""))

    if page is not None:
        rodar(page)
    else:
        with navegador(perfil=PERFIL_ATUALIZAR) as pg:
            rodar(pg)


def corrigir_interrogacoes():
    with conectar() as con:
        con.execute("""UPDATE lotes_leilao SET vendido=0, status_final='Não vendido (ficha removida)'
                       WHERE status_final LIKE '?%' AND (bruto_final IS NULL OR bruto_final='{}')""")


def ao_vivo(data_alvo=None):
    cfg = carregar()
    iniciar()
    corrigir_interrogacoes()
    data_alvo = data_alvo or date.today().isoformat()
    with navegador() as page:
        lei = next((x for x in leiloes_do_patio(page, cfg["patio"]) if x["data"] == data_alvo), None)
        if not lei:
            log("Nenhum leilão do pátio hoje.")
            return
        if lei["inicio"]:
            espera = lei["inicio"] / 1000 - time.time() - 300
            if espera > 0:
                log(f"Leilão às {datetime.fromtimestamp(lei['inicio']/1000):%H:%M}. Esperando {espera/60:.0f} min…")
                time.sleep(espera)
        log(f"Acompanhando leilão {lei['aid']}")
        with conectar() as con:
            pendentes = {r[0]: True for r in con.execute(
                "SELECT ln FROM lotes_leilao WHERE auction_id=? AND valor_final IS NULL", (lei["aid"],))}
        log(f"  {len(pendentes)} lotes já conhecidos sem resultado")
        fim = time.time() + 6 * 3600
        while time.time() < fim:
            try:
                lotes = lotes_do_leilao(page, lei["aid"])
            except Exception as e:
                log("Erro ao buscar lotes:", e)
                page.reload()
                time.sleep(30)
                continue
            agora = {l["ln"]: l for l in lotes}
            try:
                registrar_rodada(page, lei, agora, pendentes)
            except Exception:
                import traceback
                log("Erro na rodada (continuando):", traceback.format_exc())
            if not agora:
                log("Nenhum veículo restante na lista.")
                break
            log(f"  rodada ok: {len(agora)} na lista, {sum(1 for x in pendentes if x not in agora)} a finalizar")
            time.sleep(60)
        with conectar() as con:
            for ln in list(pendentes):
                try:
                    finalizar(con, page, ln, "fim do acompanhamento")
                except Exception as e:
                    log(f"  lote {ln}: erro ao finalizar: {e}")
    log("Leilão encerrado.")


def registrar_rodada(page, lei, agora, pendentes):
    with conectar() as con:
        for ln, l in agora.items():
            salvar_lote(con, l, lei["data"], lei["aid"])
            con.execute("INSERT INTO lances_hist (ln, ts, lance) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                        (ln, datetime.now().isoformat(timespec="seconds"), float(l.get("hb") or 0)))
            pendentes[ln] = True
        # moto que sumiu da lista = ja foi leiloada
        for ln in [x for x in pendentes if x not in agora]:
            finalizar(con, page, ln, "saiu da lista")
            del pendentes[ln]
            time.sleep(1)
    # durante o leilao, manda para o site a cada 5 minutos (da para acompanhar pelo celular)
    global _ultimo_envio
    if time.time() - _ultimo_envio > 300:
        _ultimo_envio = time.time()
        try:
            import sincronizar
            sincronizar.enviar(log=lambda *a: None)
        except Exception as e:
            log(f"Sincronização durante o leilão falhou: {e}")


_ultimo_envio = 0.0


def mostrar_lote(texto):
    ln = num_lote(texto)
    with navegador() as page:
        print(json.dumps(detalhe(page, ln), indent=2, ensure_ascii=False))


def login():
    with navegador(visivel=True) as page:
        page.goto(SITE + "login", wait_until="domcontentloaded")
        input("Faça login na janela que abriu e depois aperte ENTER aqui…")


def trava(nome):
    """Impede rodar dois robos iguais ao mesmo tempo."""
    import os
    arq = Path(__file__).parent / f".{nome}.lock"
    try:
        pid = int(arq.read_text())
        import subprocess
        saida = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
        # o Windows reaproveita o numero do processo: so conta se ainda for um python
        if str(pid) in saida and "python" in saida.lower():
            log(f"Já tem um '{nome}' rodando (PID {pid}). Feche aquela janela antes.")
            sys.exit(1)
    except (OSError, ValueError):
        pass
    arq.write_text(str(os.getpid()))
    import atexit
    atexit.register(lambda: arq.unlink(missing_ok=True))  # libera ao terminar, mesmo com erro


def principal():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "atualizar"
    if cmd in ("atualizar", "ao-vivo", "resultados", "favoritos"):
        trava(cmd)
        nao_dormir(True)
        # o robo grava no SQLite do PC; antes, pega do site (Postgres) seus favoritos e dados
        import db
        db.usar_local()
        try:
            import sincronizar
            sincronizar.receber(log=log)
        except Exception as e:
            log(f"Sincronização (receber) falhou: {e}")
    if cmd == "atualizar":
        atualizar()
    elif cmd == "ao-vivo":
        ao_vivo(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "resultados":
        iniciar()
        buscar_resultados()
    elif cmd == "favoritos":
        iniciar()
        with navegador(perfil=PERFIL_ATUALIZAR) as page:
            verificar_favoritos(page)
    elif cmd == "lote":
        mostrar_lote(sys.argv[2])
    elif cmd == "login":
        login()
    else:
        print(__doc__)
        return
    if cmd in ("atualizar", "ao-vivo", "resultados", "favoritos"):
        # manda para o site (Postgres) e guarda o backup leve em dados/ (JSONL) no GitHub
        try:
            import backup
            backup.salvar(log=log)
        except Exception as e:
            log(f"Backup falhou: {e}")


if __name__ == "__main__":
    try:
        principal()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        log("ERRO FATAL:", traceback.format_exc())
        raise
    finally:
        nao_dormir(False)
