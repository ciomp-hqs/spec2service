"""从规格解析出任务树。

任务树是**续跑的单位**:长程任务被打断后,下一次不必从头再来,而是知道停在哪个节点。
根节点固定是"通用层",它对应手写的 runtime;其余节点按端点的第一段路径分组。
"""
import re

ENDPOINT_RE = re.compile(
    r"^###\s*`?(?P<method>[A-Z]{3,6})\s+(?P<path>/\S*?)`?\s*(?:[:：]\s*(?P<title>.+))?$")
RESOURCE_RE = re.compile(r"^###\s+`?(?P<name>[A-Z][A-Za-z0-9_]*)`?\s*(?:[:：]\s*(?P<t>.+))?$")
ROLE_RE = re.compile(r"^-\s*`(?P<role>[a-z_]+)`")


def parse_spec(text):
    """返回 (endpoints, resources, roles)。只看标题与角色列表,不做语义理解。"""
    endpoints, resources, roles = [], [], []
    section = None
    for line in text.splitlines():
        line = line.rstrip()
        h = re.match(r"^##\s+(.+)$", line.strip())
        if h and not line.strip().startswith("###"):
            section = h.group(1).strip()
            continue
        m = ENDPOINT_RE.match(line.strip())
        if m:
            endpoints.append({
                "method": m.group("method"),
                "path": m.group("path"),
                "title": (m.group("title") or "").strip(),
            })
            continue
        m = RESOURCE_RE.match(line.strip())
        if m and m.group("name") not in ("Room",):
            resources.append(m.group("name"))
            continue
        m = ROLE_RE.match(line.strip())
        if m and section and "角色" in section:
            roles.append(m.group("role"))
    return endpoints, resources, roles


def build_tree(spec_text):
    """产出节点列表:[{code,parent,title,kind,ref,ordinal}]"""
    endpoints, resources, roles = parse_spec(spec_text)
    nodes = []

    def add(code, parent, title, kind, ref, ordinal):
        nodes.append({"code": code, "parent": parent, "title": title,
                      "kind": kind, "ref": ref, "ordinal": ordinal})

    # a 通用层:每份规格都一样,但它在任务树里是真实的一层
    add("a", None, "通用层(CONVENTIONS.md)", "infra", "runtime", 1)
    infra = [("身份校验", "auth"), ("错误信封与检查顺序", "errors"),
             ("服务时钟与时间", "clock"), ("幂等", "idempotency"),
             ("游标分页", "pagination")]
    for i, (title, ref) in enumerate(infra, start=1):
        add(f"a.{i}", "a", title, "infra", ref, 10 + i)

    # 按第一段路径分组
    groups, order = {}, []
    for ep in endpoints:
        seg = ep["path"].strip("/").split("/")[0] or "root"
        if seg not in groups:
            groups[seg] = []
            order.append(seg)
        groups[seg].append(ep)

    letter = ord("b")
    ordinal = 100
    for seg in order:
        gcode = chr(letter)
        letter += 1
        add(gcode, None, f"/{seg}", "endpoint", seg, ordinal)
        ordinal += 10
        for i, ep in enumerate(groups[seg], start=1):
            title = f"{ep['method']} {ep['path']}"
            if ep["title"]:
                title += f" · {ep['title']}"
            add(f"{gcode}.{i}", gcode, title, "endpoint",
                f"{ep['method']} {ep['path']}", ordinal)
            ordinal += 1

    # 收尾:交叉验证
    vcode = chr(letter)
    add(vcode, None, "交叉验证与回归", "verify", "conformance", ordinal + 10)
    return nodes, {"endpoints": endpoints, "resources": resources, "roles": roles}


#: 阶段完成时,把哪些节点标记为 done
def nodes_for_stage(nodes, kind):
    if kind == "contract":
        return [n["code"] for n in nodes if n["kind"] == "infra" and n["parent"] == "a"]
    if kind == "impl":
        return [n["code"] for n in nodes if n["kind"] == "endpoint" and n["parent"] != "a"]
    if kind == "verify":
        return [n["code"] for n in nodes if n["kind"] == "verify"]
    return []
