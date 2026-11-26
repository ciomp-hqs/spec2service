"""固定入口：``start.sh`` 只会执行 ``python3 -m runtime.main``。

它做三件事，顺序固定：

1. import ``app.main`` —— 生成代码在那里用 ``@route`` 注册全部端点，并定义 ``ROLES``；
2. 从 ``app.main.ROLES`` 读规格定义的角色集合（``CONVENTIONS.md §3`` 的变量部分）；
3. 前台启动，监听 ``PORT``（默认 8080），绑 ``127.0.0.1``（§1）。

入口留在 ``runtime/`` 而不是 ``app/``，是为了让"怎么启动"也是不可变的：生成代码
改不了启动参数，也就没法把服务起到别的地址或别的端口上。
"""

import importlib
import os
import sys

from .routing import Roles
from .server import serve


def _load_app_roles():
    try:
        app_main = importlib.import_module("app.main")
    except ImportError as e:
        raise SystemExit("failed to import app.main: %s" % e)
    roles = getattr(app_main, "ROLES", None)
    if not isinstance(roles, Roles):
        raise SystemExit("app.main must define ROLES = Roles(values=[...], default=...)")
    return roles


def main(argv=None):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    roles = _load_app_roles()
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "127.0.0.1")
    serve(roles, host=host, port=port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
