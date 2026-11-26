"""受控执行:agent 能用的全部工具就在这里,一共六个。

没有 run_shell。路径一律先 realpath 再检查前缀,写 ``runtime/`` 直接拒绝——
手写的骨架是只读的,生成代码只能碰 ``app/``。
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

MAX_READ = 200_000
MAX_WRITE = 400_000
TEST_TIMEOUT = 90
HEALTH_TIMEOUT = 30


class ToolError(Exception):
    pass


def _jail(root, path):
    """把 path 解析成 root 内的绝对路径;逃逸则抛错。"""
    root = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root, path.lstrip("/")))
    if target != root and not target.startswith(root + os.sep):
        raise ToolError(f"路径越界:{path} 不在 workspace 内")
    return target


def _forbid_skeleton(path, root):
    rel = os.path.relpath(path, os.path.realpath(root))
    head = rel.split(os.sep)[0]
    if head == "runtime":
        raise ToolError("runtime/ 是只读骨架,不能写入")


class Tools:
    """一个 attempt 的工具实例。每个动作都会通过 on_event 回调记录事件。"""

    def __init__(self, workspace, on_event, should_stop=lambda: False):
        self.root = os.path.realpath(workspace)
        self.on_event = on_event
        self.should_stop = should_stop
        self.calls = 0

    # --- 六个工具 -------------------------------------------------------

    def list_files(self, path="."):
        t0 = time.time()
        target = _jail(self.root, path)
        if not os.path.isdir(target):
            raise ToolError(f"不是目录:{path}")
        out = []
        for name in sorted(os.listdir(target)):
            full = os.path.join(target, name)
            out.append(name + ("/" if os.path.isdir(full) else ""))
        rel = os.path.relpath(target, self.root)
        self._log("tool", f"list_files({rel})", ", ".join(out[:40]) or "(空)",
                  int((time.time() - t0) * 1000))
        return out

    def read_file(self, path):
        t0 = time.time()
        target = _jail(self.root, path)
        if not os.path.isfile(target):
            raise ToolError(f"文件不存在:{path}")
        with open(target, encoding="utf-8", errors="replace") as f:
            data = f.read(MAX_READ)
        rel = os.path.relpath(target, self.root)
        self._log("tool", f"read_file({rel})", f"{len(data)} 字符",
                  int((time.time() - t0) * 1000))
        return data

    def write_file(self, path, content):
        t0 = time.time()
        target = _jail(self.root, path)
        _forbid_skeleton(target, self.root)
        if len(content) > MAX_WRITE:
            raise ToolError("单文件超过 400KB 上限")
        os.makedirs(os.path.dirname(target) or self.root, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(content)
        rel = os.path.relpath(target, self.root)
        self._log("tool", f"write_file({rel})", f"{len(content)} 字符",
                  int((time.time() - t0) * 1000))
        return rel

    def run_tests(self, target="service", suite="tests", env_extra=None):
        """固定命令行,固定超时,只回摘要——不给完整输出。"""
        t0 = time.time()
        base = _jail(self.root, target)
        if not os.path.isdir(base):
            raise ToolError(f"目录不存在:{target}")
        env = dict(os.environ, **(env_extra or {}))
        proc = subprocess.run(
            [_pytest_python(), "-m", "pytest", suite, "-q", "--no-header", "-x", "--tb=line"],
            cwd=base, capture_output=True, text=True, timeout=TEST_TIMEOUT, env=env,
        )
        ms = int((time.time() - t0) * 1000)
        tail = (proc.stdout or proc.stderr or "").strip().splitlines()[-12:]
        passed = proc.returncode == 0
        self._log("tool", f"run_tests({target}/{suite})",
                  ("通过" if passed else "失败") + "\n" + "\n".join(tail), ms)
        return {"passed": passed, "returncode": proc.returncode, "summary": "\n".join(tail),
                "duration_ms": ms}

    def start_service(self, target="service"):
        """固定执行 start.sh,分配端口,等健康检查。"""
        t0 = time.time()
        base = _jail(self.root, target)
        script = os.path.join(base, "start.sh")
        if not os.path.isfile(script):
            raise ToolError("start.sh 不存在")
        port = _free_port()
        env = dict(os.environ, PORT=str(port))
        proc = subprocess.Popen([script], cwd=base, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        ok = _wait_health(port, HEALTH_TIMEOUT)
        ms = int((time.time() - t0) * 1000)
        self._log("tool", f"start_service({target})",
                  f"端口 {port} · {'健康' if ok else '未就绪'}", ms)
        if not ok:
            proc.terminate()
            raise ToolError("服务未在 30 秒内就绪")
        return {"proc": proc, "port": port}

    def finish(self, summary):
        self._log("tool", "finish()", summary)
        return summary

    # -------------------------------------------------------------------

    def _log(self, kind, title, detail, ms, tokens_in=None, tokens_out=None, cost=None):
        self.calls += 1
        self.on_event(kind, title, detail, duration_ms=ms, tokens_in=tokens_in,
                      tokens_out=tokens_out, cost_usd=cost)


_PYTEST_PY = None


def _pytest_python():
    """找一个真的装了 pytest 的解释器。

    产出服务本身零依赖,但验证阶段要跑测试套件,pytest 是平台侧的依赖。
    依次尝试:显式环境变量、当前解释器、仓库 venv、系统 python3。
    """
    global _PYTEST_PY
    if _PYTEST_PY:
        return _PYTEST_PY
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.environ.get("PLATFORM_PYTEST_PYTHON"),
        sys.executable,
        os.path.join(here, "..", ".venv", "bin", "python"),
        "/usr/bin/python3",
    ]
    for c in cands:
        if not c or not os.path.isfile(c):
            continue
        try:
            r = subprocess.run([c, "-c", "import pytest"], capture_output=True, timeout=20)
            if r.returncode == 0:
                _PYTEST_PY = c
                return c
        except Exception:
            continue
    return "python3"


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait_health(port, timeout):
    import json
    import urllib.request
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/__test__/health", timeout=1) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False
