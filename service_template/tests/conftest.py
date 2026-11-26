"""启动被测服务。

刻意**通过 ``./start.sh`` 起子进程**，而不是在进程内直接 import 运行：这样这套
单测同时也是对"约定 §1：``start.sh`` 前台启动 + ``PORT`` + ``127.0.0.1`` +
``GET /__test__/health`` 30 秒内就绪"的检验。零第三方依赖这条也顺带被验证了 ——
如果 ``runtime/`` 里混进了需要 pip 安装的 import，子进程会直接起不来。
"""

import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from harness import Client

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
START_SH = os.path.join(ROOT, "start.sh")
READY_TIMEOUT_S = 30


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="session")
def base_url():
    """允许用 ``BASE_URL`` 指向一个已经起好的服务；否则自己拉一个。"""
    external = os.environ.get("BASE_URL")
    if external:
        yield external.rstrip("/")
        return

    port = _free_port()
    env = dict(os.environ)
    env["PORT"] = str(port)
    env["PYTHON"] = sys.executable  # 用跑 pytest 的那个解释器
    proc = subprocess.Popen([START_SH], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    url = "http://127.0.0.1:%d" % port
    client = Client(url)

    deadline = time.time() + READY_TIMEOUT_S
    ready = False
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read().decode(errors="replace")
            raise AssertionError("service exited during startup:\n%s" % out)
        try:
            if client.get("/__test__/health", user=None).status == 200:
                ready = True
                break
        except OSError:
            pass
        time.sleep(0.05)

    if not ready:
        proc.send_signal(signal.SIGTERM)
        raise AssertionError("service did not become ready within %ds" % READY_TIMEOUT_S)

    try:
        yield url
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()


@pytest.fixture
def api(base_url):
    """每个用例开始前 reset：清数据、清限流、清幂等、时钟回到真实时间。"""
    c = Client(base_url)
    c.reset()
    return c
