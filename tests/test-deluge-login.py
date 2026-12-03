#!/usr/bin/env python3
"""Tests for scripts/deluge-login.py and how scripts/start.sh calls it.

Needs only python3 (no Docker, no Deluge): a stand-in for deluge.config reads
and writes web.conf in Deluge's format. catalog/release-gate.py repeats the
login checks against the built image with the real Deluge.

Usage: python3 tests/test-deluge-login.py
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parent.parent
HELPER = REPO / "scripts" / "deluge-login.py"
START = REPO / "scripts" / "start.sh"
WEB_CONF = REPO / "sources" / "web.conf"

FAKE_DELUGE_CONFIG = '''
import json, os
class Config(dict):
    def __init__(self, filename, config_dir):
        self.path = os.path.join(config_dir, filename)
        text = open(self.path).read()
        decoder = json.JSONDecoder()
        self.header, end = decoder.raw_decode(text)
        super().__init__(decoder.decode(text[end:].lstrip()))
    def save(self):
        with open(self.path, "w") as conf:
            conf.write(json.dumps(self.header, indent=2) + json.dumps(dict(self), indent=2))
'''

failures = 0


def check(name, condition, detail=""):
    global failures
    if condition:
        print(f"ok   {name}")
    else:
        failures += 1
        print(f"FAIL {name} {detail}")


def web_conf(config_dir):
    text = (config_dir / "web.conf").read_text()
    decoder = json.JSONDecoder()
    _, end = decoder.raw_decode(text)
    return decoder.decode(text[end:].lstrip())


def expected_hash(config_dir, password):
    salt = web_conf(config_dir)["pwd_salt"]
    return hashlib.sha1(salt.encode() + password.encode()).hexdigest()


def run(username, password, auth=None):
    """Run the helper on a fresh config dir; return (exit, output, dir)."""
    work = Path(tempfile.mkdtemp(prefix="deluge-login-test-"))
    (work / "deluge").mkdir()
    (work / "deluge" / "config.py").write_text(FAKE_DELUGE_CONFIG)
    config_dir = work / "config"
    config_dir.mkdir()
    shutil.copy(WEB_CONF, config_dir / "web.conf")
    if auth is not None:
        (config_dir / "auth").write_text(auth)
        (config_dir / "auth").chmod(0o644)
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(work)}
    if username is not None:
        env["DELUGE_USERNAME"] = username
    if password is not None:
        env["DELUGE_PASSWORD"] = password
    result = subprocess.run([sys.executable, str(HELPER), str(config_dir)], env=env,
                            capture_output=True, text=True)
    return result.returncode, result.stdout + result.stderr, config_dir


def read_auth(config_dir):
    path = config_dir / "auth"
    return path.read_text() if path.exists() else None


def no_secret(output, password):
    return password not in output and (len(password) < 4 or password.strip() not in output)


SPECIAL = "Te$t \"q\" \\x 'y' *?[a] !1"
OTHERS = "localclient:0123456789abcdef:10\n# a comment\nfriend:FriendPass1!:5\n"

# --- passwords Deluge's auth file can hold ----------------------------------------

code, output, config = run("appuser", "Simple-Pass1")
check("fresh install writes the auth entry", read_auth(config) == "appuser:Simple-Pass1:10\n", repr(read_auth(config)))
check("fresh install: auth file mode 0600", (config / "auth").stat().st_mode & 0o777 == 0o600)
check("fresh install: Web UI password set", web_conf(config)["pwd_sha1"] == expected_hash(config, "Simple-Pass1"))
check("fresh install exits 0 and prints nothing", code == 0 and output == "", f"exit={code} output={output!r}")

code, output, config = run("appuser", SPECIAL)
check("special characters stored verbatim", read_auth(config) == f"appuser:{SPECIAL}:10\n", repr(read_auth(config)))
check("special characters: Web UI password set", web_conf(config)["pwd_sha1"] == expected_hash(config, SPECIAL))
check("special characters: exit 0", code == 0, f"exit={code} output={output!r}")

code, output, config = run("appuser", "New-Pass2", OTHERS + "appuser:Old-Pass1:5\nappuser:bro:ken:10\n")
check("existing entries for the user replaced, others kept",
      read_auth(config) == OTHERS + "appuser:New-Pass2:10\n", repr(read_auth(config)))
code, output, config = run("appuser", "New-Pass2", OTHERS + "appuser:Old-Pass1:5\n")
check("the user's auth level is kept", read_auth(config) == OTHERS + "appuser:New-Pass2:5\n",
      repr(read_auth(config)))
code, output, config = run("appuser", "New-Pass2", "appuser:12345\nappuser:Old:ADMIN\n")
check("a missing or named level becomes 10", read_auth(config) == "appuser:New-Pass2:10\n",
      repr(read_auth(config)))
check("rewritten auth file mode 0600", (config / "auth").stat().st_mode & 0o777 == 0o600)
check("a username that is a prefix of another is not matched",
      run("friend", "Pass-3x", "friendly:Keep-Me1:10\n")[2].joinpath("auth").read_text()
      == "friendly:Keep-Me1:10\nfriend:Pass-3x:10\n")

code, output, config = run("appuser", "No-Newline1", "localclient:abc:10")
check("last line without a newline is kept", read_auth(config) == "localclient:abc:10\nappuser:No-Newline1:10\n",
      repr(read_auth(config)))

# --- passwords Deluge's auth file cannot hold -------------------------------------

for label, password, reason in (
        ("colon", "Colon:Pass1!", "contains a colon"),
        ("line break", "Line\nBreak1!", "contains a line break"),
        ("carriage return", "Line\rBreak1!", "contains a line break"),
        ("trailing space", "Trailing-Pass1 ", "starts or ends with whitespace"),
        ("leading tab", "\tLeading-Pass1", "starts or ends with whitespace")):
    code, output, config = run("appuser", password, OTHERS + "appuser:Old:Pass:10\n")
    check(f"{label}: exit 2", code == 2, f"exit={code} output={output!r}")
    check(f"{label}: user's entries removed, others kept", read_auth(config) == OTHERS, repr(read_auth(config)))
    check(f"{label}: Web UI password still set", web_conf(config)["pwd_sha1"] == expected_hash(config, password))
    check(f"{label}: explains why", reason in output and "daemon logins" in output, repr(output))
    check(f"{label}: password not printed", no_secret(output, password), repr(output))

code, output, config = run("app:user", "Valid-Pass1", OTHERS)
check("colon in username: exit 2 and others kept", code == 2 and read_auth(config) == OTHERS,
      f"exit={code} auth={read_auth(config)!r}")

code, output, config = run("appuser", "Colon:Pass1!")
check("colon on fresh install: no entry written", read_auth(config) == "", repr(read_auth(config)))

# --- nothing to set ----------------------------------------------------------------

template_hash = web_conf(WEB_CONF.parent)["pwd_sha1"]
for label, username, password in (("empty password", "appuser", ""), ("no password", "appuser", None),
                                  ("no username", None, "Valid-Pass1")):
    code, output, config = run(username, password, OTHERS)
    check(f"{label}: exit 1, auth and Web UI unchanged",
          code == 1 and read_auth(config) == OTHERS and web_conf(config)["pwd_sha1"] == template_hash,
          f"exit={code} output={output!r}")

code = subprocess.run([sys.executable, str(HELPER)], capture_output=True, text=True,
                      env={"PATH": os.environ["PATH"], "DELUGE_USERNAME": "a", "DELUGE_PASSWORD": "b"}).returncode
check("missing config dir argument: exit 1", code == 1)

# --- start.sh -------------------------------------------------------------------------

start = START.read_text()
commands = [line for line in start.splitlines() if not line.lstrip().startswith("#")]
check("start.sh does not enable set -x", not any(re.search(r"\bset\s+-[a-wyz]*x", l) for l in commands))
for secret in ("DELUGE_PASSWORD", "INSTANCE_ID", "CALLBACK_TOKEN"):
    check(f"start.sh never expands {secret}", not any(re.search(r"\$\{?" + secret + r"\b", l) for l in commands))
check("start.sh no longer writes the auth file itself", not any("/auth" in l for l in commands))
check("start.sh sets the login on install, update and restart",
      sum("/scripts/deluge-login.py /torrents/config/deluge" == l.strip() for l in commands) == 3)
check("deluge-pass.py is gone", not (REPO / "scripts" / "deluge-pass.py").exists() and "deluge-pass" not in start)

sys.exit(1 if failures else 0)
