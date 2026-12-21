"""Volta a senha de uma conta para 123 (ela pede senha nova no proximo login).

Uso:  python redefinir_senha.py            conta adm
      python redefinir_senha.py joao       outra conta
Mexe no banco que o site usa (Postgres do .env) e no SQLite do PC.
"""
import sys

import db
from werkzeug.security import generate_password_hash


def redefinir(usuario="adm"):
    usuario = usuario.strip().lower()
    h = generate_password_hash("123")
    feito = []
    if db.url_banco(obrigatorio=False):
        db._iniciar_pg()
        with db.conectar_pg() as con:
            if con.execute("UPDATE usuarios SET senha_hash=?, trocar_senha=1 WHERE usuario=?", (h, usuario)).rowcount:
                feito.append("site (Neon)")
    db._iniciar_sqlite()
    with db.conectar_local() as con:
        if con.execute("UPDATE usuarios SET senha_hash=?, trocar_senha=1 WHERE usuario=?", (h, usuario)).rowcount:
            feito.append("PC (SQLite)")
    if feito:
        print(f"Senha de '{usuario}' voltou para 123 em: {', '.join(feito)}. Entre e crie uma senha nova.")
    else:
        print(f"Não achei a conta '{usuario}'.")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    redefinir(sys.argv[1] if len(sys.argv) > 1 else "adm")
