"""Envio de notificacoes para a Central de Notificacoes (API no formato da Bot API do Telegram)."""
import json
import urllib.error
import urllib.request

from config import carregar


class ErroCentral(Exception):
    pass


def configurada(cfg=None):
    cfg = cfg or carregar()
    return bool(cfg.get("central_url") and cfg.get("central_token"))


def chamar(metodo, cfg=None, **params):
    cfg = cfg or carregar()
    if not configurada(cfg):
        raise ErroCentral("Central não configurada (endereço e token na aba Favoritos).")
    url = f"{cfg['central_url'].rstrip('/')}/bot{cfg['central_token']}/{metodo}"
    req = urllib.request.Request(url, json.dumps(params).encode("utf-8"),
                                 {"content-type": "application/json", "User-Agent": "arremate/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            resp = json.load(e)
        except ValueError:
            raise ErroCentral(f"HTTP {e.code}") from None
    except OSError as e:
        raise ErroCentral(f"sem conexão com a Central: {e}") from None
    if not resp.get("ok"):
        raise ErroCentral(f"{resp.get('error_code')}: {resp.get('description')}")
    return resp["result"]


def notificar(texto, botoes=None, prioridade="normal", cfg=None, payload=None):
    """botoes: lista de linhas, cada linha lista de (texto, url)."""
    params = {"text": texto, "type": "notification", "priority": prioridade, "parse_mode": "Markdown"}
    if botoes:
        params["reply_markup"] = {"inline_keyboard": [[{"text": t, "url": u} for t, u in linha] for linha in botoes]}
    if payload:
        params["payload"] = payload
    return chamar("sendMessage", cfg, **params)
