"""ISO 8601 时间解析与输出（CONVENTIONS.md §5）。

约定只允许 ``YYYY-MM-DDTHH:MM:SS``（可带小数秒）+ **必填时区**（``Z`` 或 ``±HH:MM``）。

为什么不直接用 ``datetime.fromisoformat``：

* Python 3.10 的 ``fromisoformat`` **不接受** 尾部的 ``Z``；
* 它同时接受一堆约定不允许的形式（``2030-01-01``、``2030-01-01 10:00:00``、
  ``2030-01-01T10:00``、``+0800`` 这种无冒号偏移），会让"没带时区 → 422"这类
  用例静默放过。

所以这里先用正则把形状卡死，再交给 ``datetime`` 做日期/时间的数值合法性校验。
"""

import re
from datetime import datetime, timedelta, timezone

__all__ = ["UTC", "parse_instant", "format_instant", "try_parse_instant"]

UTC = timezone.utc

# 分组：日期 / 时间 / 小数秒 / 时区。时区分组不可选 —— 没时区直接不匹配。
_INSTANT_RE = re.compile(
    r"^(?P<y>\d{4})-(?P<mo>\d{2})-(?P<d>\d{2})"
    r"T(?P<h>\d{2}):(?P<mi>\d{2}):(?P<s>\d{2})"
    r"(?P<frac>\.\d+)?"
    r"(?P<tz>[Zz]|[+-]\d{2}:\d{2})$"
)


def try_parse_instant(value):
    """解析成功返回 aware ``datetime``（UTC），否则返回 ``None``。

    不抛异常的版本，供需要自己决定错误 code 的调用方使用。
    """
    if not isinstance(value, str):
        return None
    m = _INSTANT_RE.match(value)
    if m is None:
        return None

    frac = m.group("frac")
    # 小数秒截断到微秒；约定没限制位数，多余位数直接丢弃而不是报错。
    micro = 0
    if frac:
        digits = (frac[1:] + "000000")[:6]
        micro = int(digits)

    tz = m.group("tz")
    if tz in ("Z", "z"):
        tzinfo = UTC
    else:
        sign = 1 if tz[0] == "+" else -1
        oh, om = int(tz[1:3]), int(tz[4:6])
        if oh > 23 or om > 59:
            return None
        tzinfo = timezone(sign * timedelta(hours=oh, minutes=om))

    try:
        dt = datetime(
            int(m.group("y")), int(m.group("mo")), int(m.group("d")),
            int(m.group("h")), int(m.group("mi")), int(m.group("s")),
            micro, tzinfo=tzinfo,
        )
    except ValueError:
        # 2030-02-30T00:00:00Z / 25:00:00 之类
        return None
    # 一律归一化到 UTC：约定要求"比较时按绝对时刻比较，与输入时区无关"，
    # 统一成 UTC 之后下游比较天然就是绝对时刻比较。
    return dt.astimezone(UTC)


def parse_instant(value, field=None):
    """解析时间；失败抛 ``422 validation_error``（约定 §5）。"""
    dt = try_parse_instant(value)
    if dt is None:
        from .errors import ValidationError

        where = field or "timestamp"
        raise ValidationError("%s is not a valid ISO 8601 instant with timezone" % where)
    return dt


def format_instant(dt):
    """输出 UTC ``YYYY-MM-DDTHH:MM:SSZ``，不带小数秒（约定 §5）。

    小数秒**截断**（而不是四舍五入），与"冻结时钟取整秒"的直觉一致。
    naive datetime 视为 UTC。
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    dt = dt.astimezone(UTC)
    return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (
        dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second,
    )
