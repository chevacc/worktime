"""Единый источник «текущего времени».

Нужен, чтобы демо-режим (скриншоты, презентация) мог «заморозить» время, а тесты
подставить своё. В обычной работе это просто datetime.now().
"""
from datetime import datetime

_fixed = None


def now():
    return (_fixed or datetime.now()).replace(microsecond=0)


def today():
    return now().date()


def set_fixed(dt):
    global _fixed
    _fixed = dt
