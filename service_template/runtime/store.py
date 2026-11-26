"""内存存储原语。

约定 §1 允许数据只存在内存里，所以这里就是一组加了索引和有序遍历的 dict。
存在的意义是：生成代码不需要自己发明存储，也不需要自己实现 keyset 分页需要的
``(sort_key, id)`` 有序遍历，更不需要自己处理 ``/__test__/reset``。

行对象就是普通 ``dict``，必须带 ``id`` 键。表一律通过 ``store.table(name)`` 拿，
拿到的 ``Table`` 对象在 ``reset()`` 前后是**同一个**，所以 ``app/`` 里可以安全地
写成模块级常量。
"""

import threading

__all__ = ["Table", "Store", "store"]


class Table:
    """一张内存表。线程安全由 runtime 的全局请求锁保证，这里只做必要的自保护。"""

    def __init__(self, name, indexes=()):
        self.name = name
        self._rows = {}            # id -> dict
        self._index_fields = tuple(indexes)
        self._indexes = {f: {} for f in self._index_fields}
        self._lock = threading.RLock()

    # ---------- 写 ----------

    def insert(self, row):
        """插入一行；``row['id']`` 必填且不得重复。返回这一行。"""
        if not isinstance(row, dict) or "id" not in row:
            raise ValueError("row must be a dict with an 'id' key")
        with self._lock:
            if row["id"] in self._rows:
                raise ValueError("duplicate id in table %s: %r" % (self.name, row["id"]))
            self._rows[row["id"]] = row
            for f in self._index_fields:
                self._indexes[f].setdefault(row.get(f), set()).add(row["id"])
        return row

    def update(self, row_id, **changes):
        """就地修改一行并维护索引；返回修改后的行，不存在返回 ``None``。"""
        with self._lock:
            row = self._rows.get(row_id)
            if row is None:
                return None
            for f in self._index_fields:
                if f in changes and changes[f] != row.get(f):
                    bucket = self._indexes[f].get(row.get(f))
                    if bucket is not None:
                        bucket.discard(row_id)
                    self._indexes[f].setdefault(changes[f], set()).add(row_id)
            row.update(changes)
            return row

    def delete(self, row_id):
        """删除一行；返回是否删到了。"""
        with self._lock:
            row = self._rows.pop(row_id, None)
            if row is None:
                return False
            for f in self._index_fields:
                bucket = self._indexes[f].get(row.get(f))
                if bucket is not None:
                    bucket.discard(row_id)
            return True

    def clear(self):
        with self._lock:
            self._rows.clear()
            for f in self._index_fields:
                self._indexes[f].clear()

    # ---------- 读 ----------

    def get(self, row_id):
        """按 id 取一行，不存在返回 ``None``。"""
        with self._lock:
            return self._rows.get(row_id)

    def all(self):
        """全部行（快照 list，遍历期间可安全改表）。"""
        with self._lock:
            return list(self._rows.values())

    def count(self):
        with self._lock:
            return len(self._rows)

    def by(self, field, value):
        """按字段取行。字段建了索引走索引，否则退化成全表扫描。"""
        with self._lock:
            if field in self._indexes:
                ids = self._indexes[field].get(value, ())
                return [self._rows[i] for i in ids if i in self._rows]
            return [r for r in self._rows.values() if r.get(field) == value]

    def where(self, predicate=None, **equals):
        """按谓词 + 等值条件过滤。等值条件里有索引字段时先用索引收窄。"""
        with self._lock:
            candidates = None
            for field, value in equals.items():
                if field in self._indexes:
                    ids = self._indexes[field].get(value, set())
                    candidates = set(ids) if candidates is None else (candidates & ids)
            if candidates is None:
                rows = list(self._rows.values())
            else:
                rows = [self._rows[i] for i in candidates if i in self._rows]
        out = []
        for row in rows:
            if any(row.get(f) != v for f, v in equals.items()):
                continue
            if predicate is not None and not predicate(row):
                continue
            out.append(row)
        return out

    def sorted_by(self, key=None, rows=None, reverse=False):
        """按 ``(key(row), row['id'])`` 排序，给 keyset 分页用。

        ``key`` 为 ``None`` 时等价于按 id 排序（约定 §7 的码点序）。
        """
        rows = self.all() if rows is None else list(rows)
        if key is None:
            return sorted(rows, key=lambda r: r["id"], reverse=reverse)
        return sorted(rows, key=lambda r: (key(r), r["id"]), reverse=reverse)


class Store:
    """表的集合。``reset()`` 清空所有表但保留表对象。"""

    def __init__(self):
        self._tables = {}
        self._lock = threading.RLock()

    def table(self, name, indexes=()):
        """取（或首次创建）一张表。重复调用返回同一个对象。"""
        with self._lock:
            t = self._tables.get(name)
            if t is None:
                t = Table(name, indexes=indexes)
                self._tables[name] = t
            elif indexes and tuple(indexes) != t._index_fields:
                raise ValueError(
                    "table %s already exists with different indexes" % name)
            return t

    def tables(self):
        with self._lock:
            return dict(self._tables)

    def reset(self):
        with self._lock:
            for t in self._tables.values():
                t.clear()


#: 进程级单例。``app/`` 直接 ``from runtime import store``。
store = Store()
