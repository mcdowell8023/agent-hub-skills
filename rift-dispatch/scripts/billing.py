"""Classify provider billing fields without treating absent or rounded data as free."""
from decimal import Decimal, InvalidOperation
import math


def is_zero(value):
    if isinstance(value, bool) or not isinstance(value, (str, float, int, Decimal)):
        return False
    try:
        return Decimal(str(value)).is_zero()
    except InvalidOperation:
        return False


def num(v):
    """把计费字段规整成 float；认不出返回 None。数字字符串（"0.1"）认；布尔不认（True 会被 isinstance 当成 int）。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        x = float(v)
    elif isinstance(v, str):
        try:
            x = float(v.strip())
        except ValueError:
            return None
    else:
        return None
    return None if math.isnan(x) else x


def classify(v):
    """⇒ ('free', 0.0) / ('billed', x) / ('unknown', None)"""
    x = num(v)
    if x is None or x < 0 or (x == 0 and not is_zero(v)):
        return 'unknown', None
    return ('free', 0.0) if x == 0 else ('billed', x)
