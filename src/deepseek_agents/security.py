"""Trust boundaries shared by registration, tools and outbound requests."""

import os
import re
import stat
import sys
import tempfile
from pathlib import Path


class Denied(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Denied(reason)


def home():
    return Path(
        os.environ.get(
            "DS_AGENTS_HOME", Path.home() / "Library/Application Support/deepseek-codex-agents"
        )
    ).absolute()


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    s = path.lstat()
    require(
        stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
        "private directory must be owned by you and mode 0700",
    )
    return path


def private_bytes(path):
    st = path.lstat()
    require(
        stat.S_ISREG(st.st_mode)
        and st.st_uid == os.getuid()
        and stat.S_IMODE(st.st_mode) == 0o600
        and st.st_nlink == 1,
        "expected private 0600 file",
    )
    return path.read_bytes()


def atomic(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def enter_keychain_host(*args):
    """Re-enter only the installed runtime. Development and staging can still run offline."""
    os.environ.pop("DEEPSEEK_API_KEY", None)
    if "_ds_keychain" in sys.builtin_module_names or sys.platform != "darwin":
        return
    runtime = Path(sys.prefix)
    host = runtime / "bin/ds-keychain-host"
    if runtime.name == "venv" and host.is_file() and not host.is_symlink():
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DYLD_", "PYTHON"))}
        os.execve(host, [str(host), *args], env)


def _lookup(secret, account="api"):
    # Never accept a Python module supplied by a checkout, plugin or PYTHONPATH.
    require("_ds_keychain" in sys.builtin_module_names, "use the installed macOS Keychain host")
    import _ds_keychain

    try:
        return _ds_keychain.lookup(secret, account)
    except (PermissionError, ValueError):
        raise Denied("shared Keychain locked, invalid or access denied") from None


def credential_present(account="api"):
    return (_lookup(False) if account == "api" else _lookup(False, account)) is True


def credential(root, account="api"):
    # The shared native identity is independent of job and project paths.
    data = _lookup(True) if account == "api" else _lookup(True, account)
    if data is None:
        return "", "missing"
    require(
        isinstance(data, bytes)
        and re.fullmatch(rb"[A-Za-z0-9._~+/=-]{1,512}", data)
        and (account != "api" or len(data) >= 10),
        "invalid shared Keychain credential",
    )
    return data.decode("ascii"), "shared_keychain"


BLOCKED = re.compile(
    r"(?i)(?:^\.|private[-_]?key|id_(?:rsa|ed25519|dsa|ecdsa)|secret|credentials?|keychain|passwd|password|production|^prod(?:$|[._-])|auth\.json|api[-_]?key|^token[s.]|^personal|^customers?|^contacts?|^users?\.(?:csv|json)|^(?:agents|claude|skill)\.md$|\.(?:pem|key|p12|p8|pfx|keystore|mobileprovision|sqlite\d*|db|kdbx|gpg|env|der|cer|crt|log|csv|tfstate|ovpn|jks)$)"
)
SECRET = re.compile(r"""(?ix)
-----BEGIN[^\n]*PRIVATE[ ]KEY-----|(?:sk-|gh[opusr]_|github_pat_|xox[baprs]-|AKIA|ASIA|LTAI)[a-z0-9_-]{12,}
|(?:password|passwd|secret|access[_-]?key[_-]?(?:id|secret)|(?:access|refresh)[_-]?token|token|api[_-]?key|authorization|cookie)["']?\s*[:=]\s*["']?[^\s"',;]{3,}
|bearer\s+[a-z0-9._-]{8,}|://[^\s/@:]+:[^\s/@]+@
|[\w.+-]{1,64}@[\w.-]{1,253}\.[a-z]{2,}|(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)
|(?<!\d)\d{17}[\dx](?!\d)|/Users/[^/\s]+/|/home/[^/\s]+/
""")


def safe_text(s):
    require(
        isinstance(s, str) and "\x00" not in s and not SECRET.search(s),
        "sensitive or binary content refused",
    )
    return s


def redact(s):
    return SECRET.sub("[redacted]", s) if "PRIVATE KEY-----" not in s else "[redacted]"


def normal(p):
    require(
        isinstance(p, str)
        and 0 < len(p.encode()) <= 768
        and "\\" not in p
        and ":" not in p
        and not p.startswith(("/", "~", "-")),
        "invalid relative path",
    )
    require(all(ord(c) >= 32 and ord(c) != 127 for c in p), "invalid characters")
    require(
        all(part and not BLOCKED.search(part) for part in p.split("/")), "blocked path or traversal"
    )
    return safe_text(p)


def within(p, scopes):
    return any(p == s or p.startswith(s + "/") for s in scopes)


def checked(root, name, scopes):
    require(within(normal(name), scopes), "outside allowed paths")
    p = root
    for part in name.split("/"):
        p = p / part
        require(not p.is_symlink(), "symlink refused")
    require(p.resolve().is_relative_to(root.resolve()), "path escapes workspace")
    if p.exists():
        info = p.stat()
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "regular non-linked file required"
        )
    return p


def explicit(quote):
    q = quote.strip()
    require(
        0 < len(q) <= 120
        and not re.search(
            r"不|禁止|别|无需|取消|否|吗|[?？“”「」『』‘’\x22`]|这句话|原文|举例|假如|转述|解释|示例|例句|如何|怎么|翻译|引用|假设|如果|(?:do not|never|don.t|no |without|example|translate|how to|should|could|whether)\b",
            q,
            re.IGNORECASE,
        ),
        "explicit user instruction required",
    )
    ds = r"(?:deepseek|(?<![a-z])ds(?![a-z]))"
    action = r"(?:委派|委托|交给|使用|请用|调用|让|用|调度|派给|派发|启动|安排|分配给|delegate|use|ask|invoke|run|start)"
    lead = r"^(?:(?:请|现在|麻烦|直接|通过|帮我|把|请你|please\s+|请通过|你|用)\s*){0,4}"
    patterns = [
        action + r".{0,24}" + ds,
        ds + r".{0,20}(?:并行|负责|执行|处理|检查|修复|实现|审查|启动|来做|委派|编写|完成|分析)",
        r"\$deepseek-delegation\b",
    ]
    require(
        any(re.search(lead + pat, q, re.IGNORECASE) for pat in patterns),
        "quote an explicit DS delegation instruction",
    )
