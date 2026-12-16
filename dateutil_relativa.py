"""Somar meses a uma data (sem depender de bibliotecas extras)."""
import calendar
from datetime import date


def somar_meses(iso, meses):
    d = date.fromisoformat(iso)
    m = d.month - 1 + meses
    ano, mes = d.year + m // 12, m % 12 + 1
    return date(ano, mes, min(d.day, calendar.monthrange(ano, mes)[1])).isoformat()
