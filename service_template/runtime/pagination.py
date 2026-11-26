"""keyset 游标分页（CONVENTIONS.md §9）。

为什么必须是 keyset 而不是 offset：约定要求"翻页过程中有插入或删除时，已返回过
的条目不能再次出现，没有变化的条目不能被跳过"。offset 游标在第 1 页之前插入一条
就会把第 2 页整体右移，导致一条重复；删除一条则会跳过一条。keyset 游标记的是
"上一页最后一条的位置 ``(sort_key, id)``"，下一页取的是严格大于这个位置的行，
插入/删除只影响"有没有新行落进后面的区间"，不会让未变的行重复或丢失。

游标是不透明的 base64url 串，内容是 ``[sort_key, id]`` 的 JSON。解码失败、
JSON 不合法、结构不对 → ``422 validation_error``（约定要求"无法识别 → 422"）。

``next_cursor`` 只有在"本次请求时后面确实没有更多数据"时才是 ``null``：实现上多
取一行来判断，而不是用 ``len(items) < limit`` 这种近似。
"""

import base64
import binascii
import json
import re

from .errors import ValidationError

__all__ = ["DEFAULT_LIMIT", "MAX_LIMIT", "parse_limit", "encode_cursor",
           "decode_cursor", "paginate"]

DEFAULT_LIMIT = 20
MIN_LIMIT = 1
MAX_LIMIT = 100


#: 只认 ASCII 十进制整数。刻意**不**用 ``str.isdigit()``：它对 "٣"（Arabic-Indic
#: digit three）这类非 ASCII 数字也返回 True，而 ``int()`` 还真能解析它们，于是
#: ``?limit=٣`` 会被静默接受。约定说的"整数"指的是 JSON/HTTP 里的十进制写法。
_INT_RE = re.compile(r"^[+-]?[0-9]+$")


def parse_limit(raw):
    """``limit``：整数 1–100，默认 20；不合法 → 422（约定 §9）。

    * 参数**缺失** → 默认 20。
    * 参数存在但为空串（``?limit=``）、带空白、带小数点、科学计数法、十六进制、
      非 ASCII 数字 → 不合法 → 422。既然约定说"整数"，宽松解析只会把错误藏起来。
    """
    if raw is None:
        return DEFAULT_LIMIT
    if not isinstance(raw, str) or not _INT_RE.match(raw):
        raise ValidationError("limit must be an integer between 1 and 100")
    n = int(raw)
    if n < MIN_LIMIT or n > MAX_LIMIT:
        raise ValidationError("limit must be an integer between 1 and 100")
    return n


def encode_cursor(sort_key, row_id):
    raw = json.dumps([sort_key, row_id], separators=(",", ":"), ensure_ascii=False)
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(raw):
    """解出 ``(sort_key, id)``；任何无法识别的输入 → 422。"""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ValidationError("cursor is not recognized")
    pad = "=" * (-len(raw) % 4)
    try:
        data = base64.urlsafe_b64decode(raw + pad)
        parsed = json.loads(data.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ValidationError("cursor is not recognized")
    if not isinstance(parsed, list) or len(parsed) != 2 or not isinstance(parsed[1], str):
        raise ValidationError("cursor is not recognized")
    return parsed[0], parsed[1]


def paginate(rows, limit, cursor, key=None, id_key="id", shape=None):
    """对**已按 ``(key, id)`` 升序排好**的 ``rows`` 做 keyset 切片。

    :param rows:   全量候选行（已过滤、已排序）
    :param limit:  已经校验过的页大小
    :param cursor: ``decode_cursor`` 的结果，或 ``None``
    :param key:    取排序键的函数；``None`` 表示排序键就是 id
    :param shape:  可选，把行映射成响应体的函数
    :return: ``{"items": [...], "next_cursor": str | None}``
    """
    def sort_key_of(row):
        return row[id_key] if key is None else key(row)

    start = 0
    if cursor is not None:
        ck, cid = cursor
        # 严格大于游标位置。排序键类型不一致时的比较异常也算"无法识别的游标"。
        lo, hi = 0, len(rows)
        try:
            while lo < hi:
                mid = (lo + hi) // 2
                if (sort_key_of(rows[mid]), rows[mid][id_key]) <= (ck, cid):
                    lo = mid + 1
                else:
                    hi = mid
        except TypeError:
            raise ValidationError("cursor is not recognized")
        start = lo

    window = rows[start:start + limit + 1]  # 多取一行，用来判断"后面还有没有"
    page = window[:limit]
    has_more = len(window) > limit

    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = encode_cursor(sort_key_of(last), last[id_key])

    items = [shape(r) for r in page] if shape is not None else list(page)
    return {"items": items, "next_cursor": next_cursor}
