"""CONVENTIONS.md §1 启动 / §2 请求与响应 / §4 错误信封。"""

import ast
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _strip_docstrings(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            body = node.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                node.body = body[1:] or [ast.Pass()]
    return tree


# ---------------------------------------------------------------- §1 启动

def test_health_is_ready(api):
    # conftest 已经靠 health 判定过就绪；这里再直接断一次形状。
    r = api.get("/__test__/health", user=None)
    assert r.status == 200, r


def test_start_sh_is_executable():
    path = os.path.join(ROOT, "start.sh")
    assert os.path.exists(path)
    assert os.access(path, os.X_OK), "start.sh must be executable"


def test_runtime_has_no_third_party_imports():
    """硬约束：``runtime/`` 只允许标准库 import。

    做法：用 ``-S``（不加载 site，因而看不到任何 site-packages）的解释器去 import
    整个 ``runtime`` 包。若混进了第三方依赖，这里会直接 ImportError。
    """
    code = (
        "import importlib, pkgutil, runtime\n"
        "for m in pkgutil.iter_modules(runtime.__path__):\n"
        "    importlib.import_module('runtime.' + m.name)\n"
        "print('ok')\n"
    )
    out = subprocess.run([sys.executable, "-S", "-c", code], cwd=ROOT,
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout


def test_app_does_not_reimplement_generic_checks():
    """``app/`` 不得自己实现通用检查：靠源码扫描禁止几类 import / 字面量。"""
    banned = [
        (r"\bdatetime\.now\b", "app must take time from ctx.now()"),
        (r"\btime\.time\(", "app must take time from ctx.now()"),
        (r"X-User-Id", "identity is runtime's job"),
        (r"X-Role", "role parsing is runtime's job"),
        (r"Idempotency-Key", "idempotency is runtime's job"),
        (r"unauthenticated", "401 is runtime's job"),
        (r"invalid_json", "400 is runtime's job"),
        (r"rate_limited", "429 is runtime's job"),
        (r"\"error\"\s*:", "the error envelope is runtime's job"),
        (r"\bbase64\b", "cursor encoding is runtime's job"),
    ]
    app_dir = os.path.join(ROOT, "app")
    for name in sorted(os.listdir(app_dir)):
        if not name.endswith(".py"):
            continue
        src = open(os.path.join(app_dir, name), encoding="utf-8").read()
        # 只扫描**代码**：用 ast 剥掉 docstring，再 unparse（注释也一并消失），
        # 这样"文档里提到某句话"不会被误判成"代码里用了它"。
        code = ast.unparse(_strip_docstrings(ast.parse(src)))
        for pattern, why in banned:
            assert re.search(pattern, code) is None, \
                "%s matches %r: %s" % (name, pattern, why)


# ---------------------------------------------------------------- §2 未知路由

def test_unknown_route_is_404(api):
    r = api.get("/definitely-not-a-route")
    assert r.status == 404 and r.code == "not_found", r


def test_known_path_wrong_method_is_404(api):
    # 约定的错误表里没有 405。
    r = api.request("DELETE", "/widgets")
    assert r.status == 404 and r.code == "not_found", r


def test_known_route_is_not_404(api):
    assert api.get("/widgets").status == 200


# ---------------------------------------------------------------- §2 请求体

def test_empty_body_equals_empty_object(api):
    """``POST`` 空请求体等同 ``{}`` —— 所以这里应当是 422（缺 name），不是 400。"""
    r = api.request("POST", "/widgets", raw="")
    assert r.status == 422 and r.code == "validation_error", r


def test_no_body_at_all_equals_empty_object(api):
    r = api.request("POST", "/widgets")
    assert r.status == 422 and r.code == "validation_error", r


def test_whitespace_only_body_equals_empty_object(api):
    r = api.request("POST", "/widgets", raw="   \n  ")
    assert r.status == 422, r


def test_malformed_json_is_400(api):
    r = api.request("POST", "/widgets", raw="{not json")
    assert r.status == 400 and r.code == "invalid_json", r


def test_valid_json_but_not_object_is_400(api):
    for raw in ("[]", '["a"]', '"a string"', "42", "true", "null", "1.5"):
        r = api.request("POST", "/widgets", raw=raw)
        assert r.status == 400 and r.code == "invalid_json", (raw, r)


def test_object_body_is_accepted(api):
    r = api.post("/widgets", {"name": "Alpha", "size": 3})
    assert r.status == 201, r


def test_patch_also_validates_body(api):
    w = api.post("/widgets", {"name": "Alpha", "size": 3}).json
    r = api.request("PATCH", "/widgets/%s" % w["id"], raw="[1]", role="admin")
    assert r.status == 400 and r.code == "invalid_json", r


# ---------------------------------------------------------------- §4 错误信封

def test_error_envelope_shape(api):
    r = api.get("/widgets/nope")
    assert r.status == 404
    assert set(r.json) == {"error"}
    assert isinstance(r.json["error"]["code"], str)
    assert isinstance(r.json["error"]["message"], str)


def test_error_envelope_supports_extra_fields(api):
    first = api.post("/widgets", {"name": "Alpha", "size": 3}).json
    r = api.post("/widgets", {"name": "  Alpha ", "size": 4}, user="bob")
    assert r.status == 409 and r.code == "duplicate_widget_name", r
    assert r.json["error"]["conflicting_widget_id"] == first["id"]


def test_responses_are_json_content_type(api):
    r = api.get("/widgets")
    assert r.headers.get("Content-Type", "").startswith("application/json")
    assert json.loads(r.text) == r.json
