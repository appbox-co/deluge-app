#!/usr/bin/env python3
"""Release gate for a newly built Deluge image.

Usage: catalog/release-gate.py repo.cylo.net/deluge:<tag>

Run on the dedicated builder after `docker build` and before `docker push`.
Exits zero only when the local image passes every check below and the
authenticated registry reports that the tag does not exist yet.

1. Registry: the previous release tag must be readable (proves registry
   authentication and transport) and the new tag must be definitively absent.
2. Package versions: Deluge 2.2.0 with libtorrent 2.0.10.
3. Fresh install with one TCP and two combined ports: daemon and torrent TCP
   reachable, DHT ping answered through the UDP torrent port, Web UI answers,
   deluged and deluge-web both run with a 65535 open-files soft limit. The
   password (quotes, backslash, $, *, spaces) logs in to the Web UI and the
   daemon, a wrong one does not, and the installed callback was accepted once.
4. Restart of the same container: same checks, no second callback.
5. Update from the previous published image on the same volume: test data and
   the customer's Deluge and ltConfig preferences kept, same checks after
   recreation and after a further restart.
6. A password with a colon, which Deluge's auth file cannot hold: installed
   with the previous image, then updated. The new image removes the malformed
   auth entry, logs why daemon logins are off, keeps the Web UI login working
   and finishes the update. Recreating with a valid password turns daemon
   logins back on.

No container log of the new image may contain the password or the callback
token.

Test containers use a disposable bridge, a test volume and a stubbed install
callback. No customer data, production API or tracker is used.
"""
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid

PREVIOUS_IMAGE = "repo.cylo.net/deluge@sha256:33b1fb5c4d511645db551bdf6486033b9eca6839b70c021d01f52132631a158c"
PREVIOUS_TAG = "repo.cylo.net/deluge:2.2.0-lt-2.0.10.0-3"
# Customer preferences that differ from the image templates; an update must keep them.
# DHT stays on: verify() needs a DHT reply through the UDP torrent port.
CORE_PREFS = {"max_active_downloading": 4, "max_connections_global": 300,
              "max_connections_per_torrent": 60, "max_upload_slots_global": 150,
              "move_completed": False, "stop_seed_ratio": 0.5}
LTCONFIG_PREFS = {"connections_limit": 1234}
NOFILE = 65535
PREFIX = "deluge-release-gate-" + uuid.uuid4().hex[:12]
# Test-only credentials. The password has the characters a shell mangles.
USERNAME = "gatetest"
PASSWORD = "Gate \"q\" \\x $HOME *'1"
COLON_PASSWORD = "Gate:colon:Pass1!"
TOKEN = uuid.uuid4().hex
CALLBACK_OK = "[appbox-callback] instance deluge-release-gate: installed callback accepted (HTTP 200)"
containers = []
volumes = []


def docker(*args, check=True):
    result = subprocess.run(["docker", *args], text=True, capture_output=True)
    if check and result.returncode:
        raise RuntimeError(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def check_registry(image):
    result = subprocess.run(["docker", "manifest", "inspect", PREVIOUS_TAG],
                            text=True, capture_output=True)
    if result.returncode:
        sys.exit(f"FAIL registry: cannot read {PREVIOUS_TAG}; state is indeterminate: {result.stderr.strip()}")
    result = subprocess.run(["docker", "manifest", "inspect", image],
                            text=True, capture_output=True)
    if result.returncode == 0:
        sys.exit(f"FAIL registry: {image} already exists; refusing to replace it")
    if result.stderr.strip() != f"no such manifest: {image}":
        sys.exit(f"FAIL registry: state of {image} is indeterminate: {result.stderr.strip()}")
    print(f"PASS registry readable and {image} not yet published", flush=True)


def check_versions(image):
    out = docker("run", "--rm", "--platform", "linux/amd64", "--entrypoint", "deluged",
                 image, "--version")
    assert re.search(r"^deluged 2\.2\.0$", out, re.M), out
    assert re.search(r"^libtorrent: 2\.0\.10(\.\d+)?$", out, re.M), out
    print("PASS Deluge 2.2.0 with libtorrent 2.0.10", flush=True)


def free_ports():
    held = []
    try:
        ports = []
        for _ in range(3):
            tcp = socket.socket()
            tcp.bind(("127.0.0.1", 0))
            port = tcp.getsockname()[1]
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", port))
            held.extend((tcp, udp))
            ports.append(port)
        return ports
    finally:
        for sock in held:
            sock.close()


def start(name, image, ports, stub, password=PASSWORD, volume=PREFIX):
    # Production containers get nofile 65535:65535 from the catalogue ulimits.
    args = ["run", "-d", "--name", name, "--platform", "linux/amd64",
            "--network", PREFIX, "--init", "--log-driver", "json-file",
            "--ulimit", f"nofile={NOFILE}:{NOFILE}",
            "--mount", f"type=volume,src={volume},dst=/torrents",
            "--mount", f"type=bind,src={stub},dst=/release-test/bin,readonly",
            "-e", "PATH=/release-test/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "-e", f"INSTANCE_ID=deluge-release-gate?callback_token={TOKEN}",
            "-e", f"DELUGE_USERNAME={USERNAME}", "-e", f"DELUGE_PASSWORD={password}",
            "-e", f"DAEMON_PORT={ports[0]}", "-e", f"FIRST_PORT={ports[1]}",
            "-e", f"LAST_PORT={ports[2]}",
            "-p", f"127.0.0.1:{ports[0]}:{ports[0]}/tcp"]
    for port in ports[1:]:
        args.extend(["-p", f"127.0.0.1:{port}:{port}/tcp", "-p", f"127.0.0.1:{port}:{port}/udp"])
    containers.append(name)
    docker(*args, image)


def soft_nofile(name, program):
    status = docker("exec", name, "supervisorctl", "pid", program)
    code = f"""
import os, re
children = [int(p) for p in os.listdir('/proc') if p.isdigit()]
def descendants(root):
    found, frontier = [], [root]
    while frontier:
        parent = frontier.pop()
        for pid in children:
            try:
                ppid = int(open(f'/proc/{{pid}}/stat').read().rsplit(')', 1)[1].split()[1])
            except OSError:
                continue
            if ppid == parent:
                found.append(pid); frontier.append(pid)
    return found
for pid in [{int(status)}] + descendants({int(status)}):
    try:
        comm = open(f'/proc/{{pid}}/comm').read().strip()
    except OSError:
        continue
    if comm == '{program}':
        limits = open(f'/proc/{{pid}}/limits').read()
        print(re.search(r'Max open files\\s+(\\d+)', limits).group(1)); break
"""
    return int(docker("exec", name, "python3", "-c", code))


CONF_CODE = """
import json, pathlib, sys
def load(p):
    s = p.read_text(); d = json.JSONDecoder(); h, n = d.raw_decode(s); return h, d.decode(s[n:].lstrip())
def save(p, h, c):
    p.write_text(json.dumps(h, indent=4) + json.dumps(c, indent=4, sort_keys=True))
base = pathlib.Path('/torrents/config/deluge')
core, lt = base / 'core.conf', base / 'ltconfig.conf'
if sys.argv[1] == 'set':
    prefs = json.loads(sys.argv[2])
    h, c = load(core); c.update(prefs['core']); save(core, h, c)
    h, c = load(lt); c['settings'].update(prefs['ltconfig']); save(lt, h, c)
else:
    c = load(core)[1]; l = load(lt)[1]['settings']
    print(json.dumps({'core': {k: c.get(k) for k in json.loads(sys.argv[2])['core']},
                      'ltconfig': {k: l.get(k) for k in json.loads(sys.argv[2])['ltconfig']}}))
"""


def prefs_arg():
    return json.dumps({"core": CORE_PREFS, "ltconfig": LTCONFIG_PREFS})


def set_prefs(image):
    # Edit the stopped volume, as a customer would have done through Deluge.
    docker("run", "--rm", "--platform", "linux/amd64", "--entrypoint", "python3",
           "--mount", f"type=volume,src={PREFIX},dst=/torrents",
           image, "-c", CONF_CODE, "set", prefs_arg())


def check_prefs(name):
    found = json.loads(docker("exec", name, "python3", "-c", CONF_CODE, "get", prefs_arg()))
    assert found == {"core": CORE_PREFS, "ltconfig": LTCONFIG_PREFS}, found


LOGIN_CODE = """
import json, os, urllib.request
from deluge_client import DelugeRPCClient
def web(password):
    body = json.dumps({"method": "auth.login", "params": [password], "id": 1}).encode()
    request = urllib.request.Request("http://127.0.0.1:8112/json", body,
                                     {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(request, timeout=5))["result"]
def daemon(password):
    client = DelugeRPCClient("127.0.0.1", int(os.environ["DAEMON_PORT"]),
                             os.environ["DELUGE_USERNAME"], password)
    try:
        client.connect()
        return bool(client.connected)
    except Exception:
        return False
password = os.environ["DELUGE_PASSWORD"]
print(json.dumps({"web": web(password), "web_wrong": web(password + "x"),
                  "daemon": daemon(password), "daemon_wrong": daemon(password + "x")}))
"""

# Reports which auth lines Deluge would reject and whose entries exist,
# never the passwords.
AUTH_CODE = """
import json
lines = [l.strip() for l in open('/torrents/config/deluge/auth')]
lines = [l for l in lines if l and not l.startswith('#')]
print(json.dumps({"malformed": sum(len(l.split(':')) != 3 for l in lines),
                  "users": sorted(l.split(':')[0] for l in lines)}))
"""


def check_logins(name, daemon_login):
    want = {"web": True, "web_wrong": False, "daemon": daemon_login, "daemon_wrong": False}
    deadline = time.monotonic() + 60
    while True:
        try:
            found = json.loads(docker("exec", name, "/opt/venv/bin/python", "-c", LOGIN_CODE))
            assert found == want, found
            break
        except (AssertionError, RuntimeError, ValueError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    auth = json.loads(docker("exec", name, "python3", "-c", AUTH_CODE))
    assert auth["malformed"] == 0, auth
    assert (USERNAME in auth["users"]) == daemon_login, auth
    print(f"PASS {name}: Web UI login, daemon login {'on' if daemon_login else 'off'}, "
          "auth file well formed", flush=True)


def check_log(name, password, callbacks, *expected):
    """The new image's log: no secrets, the expected callbacks and messages."""
    deadline = time.monotonic() + 30
    while True:
        result = subprocess.run(["docker", "logs", name], text=True, capture_output=True)
        text = result.stdout + result.stderr
        try:
            assert password not in text, f"{name}: the Deluge password is in the container log"
            assert TOKEN not in text, f"{name}: the callback token is in the container log"
            assert text.count(CALLBACK_OK) == callbacks, f"{name}: {text.count(CALLBACK_OK)} callbacks"
            for message in expected:
                assert message in text, f"{name}: log lacks {message!r}"
            break
        except AssertionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    print(f"PASS {name}: log has no password or token, {callbacks} callback(s)", flush=True)


def verify(name, ports, expect_nofile=True):
    # Deluge config files contain a format header followed by the config object.
    config_code = """
import json, pathlib
s=pathlib.Path('/torrents/config/deluge/core.conf').read_text()
d=json.JSONDecoder(); _,n=d.raw_decode(s); c=d.decode(s[n:].lstrip())
print(json.dumps({k:c[k] for k in ('listen_ports','daemon_port','random_port')}))
"""
    web_code = "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1/', timeout=5).status)"
    deadline = time.monotonic() + 120
    while True:
        try:
            config = json.loads(docker("exec", name, "python3", "-c", config_code))
            assert config["listen_ports"] == [ports[1], ports[1]], config
            assert config["daemon_port"] == ports[0], config
            assert config["random_port"] is False, config
            for port in ports[:2]:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    pass
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                udp.settimeout(2)
                ping = b'd1:ad2:id20:abcdefghijklmnopqrste1:q4:ping1:t2:ab1:y1:qe'
                udp.sendto(ping, ("127.0.0.1", ports[1]))
                reply, _ = udp.recvfrom(4096)
                assert b'1:t2:ab' in reply and b'1:y1:r' in reply, 'Unexpected UDP response'
            status = docker("exec", name, "supervisorctl", "status")
            states = {line.split()[0]: line.split()[1] for line in status.splitlines() if len(line.split()) > 1}
            assert states.get("deluged") == "RUNNING", status
            assert states.get("deluge-web") == "RUNNING", status
            assert docker("exec", name, "python3", "-c", web_code) == "200"
            limits = {p: soft_nofile(name, p) for p in ("deluged", "deluge-web")}
            break
        except (AssertionError, OSError, RuntimeError, ValueError, json.JSONDecodeError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    if expect_nofile:
        assert limits == {"deluged": NOFILE, "deluge-web": NOFILE}, limits
    print(f"PASS {name}: config, TCP/UDP ports, Web UI; open-files soft limits {limits}", flush=True)
    return limits


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"repo\.cylo\.net/deluge:[A-Za-z0-9._-]+", sys.argv[1]):
        sys.exit("usage: release-gate.py repo.cylo.net/deluge:<tag>")
    image = sys.argv[1]
    docker("image", "inspect", image)
    check_versions(image)

    with tempfile.TemporaryDirectory(prefix=PREFIX + "-") as temp:
        stub = Path(temp)
        stub.chmod(0o755)
        curl = stub / "curl"
        # appbox-installed-callback reads only the status code (-w); the
        # previous image's start.sh greps a full response for "200".
        curl.write_text('#!/bin/sh\ncase "$*" in *http_code*) printf 200 ;; '
                        '*) printf "HTTP/1.1 200 OK\\r\\n\\r\\n" ;; esac\n')
        curl.chmod(0o755)
        docker("network", "create", PREFIX)
        docker("volume", "create", PREFIX)
        try:
            ports = free_ports()
            fresh = PREFIX + "-fresh"
            start(fresh, image, ports, str(stub))
            verify(fresh, ports)
            check_logins(fresh, daemon_login=True)
            check_log(fresh, PASSWORD, 1)
            docker("restart", fresh)
            verify(fresh, ports)
            check_logins(fresh, daemon_login=True)
            check_log(fresh, PASSWORD, 1)
            docker("rm", "-f", fresh)
            containers.remove(fresh)
            docker("volume", "rm", PREFIX)
            docker("volume", "create", PREFIX)

            # Existing customer data from the previous published image.
            old = PREFIX + "-previous"
            start(old, PREVIOUS_IMAGE, ports, str(stub))
            before = verify(old, ports, expect_nofile=False)
            print(f"INFO previous image open-files soft limits {before}", flush=True)
            docker("exec", old, "sh", "-c", "printf preserved > /torrents/release-gate-marker")
            docker("stop", old)
            docker("rm", old)
            containers.remove(old)
            set_prefs(image)

            updated = PREFIX + "-updated"
            start(updated, image, ports, str(stub))
            verify(updated, ports)
            assert docker("exec", updated, "cat", "/torrents/release-gate-marker") == "preserved"
            check_prefs(updated)
            check_logins(updated, daemon_login=True)
            check_log(updated, PASSWORD, 1)
            docker("restart", updated)
            verify(updated, ports)
            check_prefs(updated)
            check_logins(updated, daemon_login=True)
            check_log(updated, PASSWORD, 1)
            print("PASS update from previous image kept data and preferences, raised limits", flush=True)
            docker("rm", "-f", updated)
            containers.remove(updated)

            # A colon password: installed by the previous image, which wrote a
            # malformed auth line, then updated, then changed to a valid one.
            colon_volume = PREFIX + "-colon"
            docker("volume", "create", colon_volume)
            volumes.append(colon_volume)
            old = PREFIX + "-colon-previous"
            start(old, PREVIOUS_IMAGE, ports, str(stub), COLON_PASSWORD, colon_volume)
            verify(old, ports, expect_nofile=False)
            docker("rm", "-f", old)
            containers.remove(old)
            colon = PREFIX + "-colon-updated"
            start(colon, image, ports, str(stub), COLON_PASSWORD, colon_volume)
            verify(colon, ports)
            check_logins(colon, daemon_login=False)
            check_log(colon, COLON_PASSWORD, 1,
                      "[deluge-login] The Deluge password contains a colon (:), which Deluge's auth file cannot store.")
            docker("rm", "-f", colon)
            containers.remove(colon)
            fixed = PREFIX + "-colon-fixed"
            start(fixed, image, ports, str(stub), PASSWORD, colon_volume)
            verify(fixed, ports)
            check_logins(fixed, daemon_login=True)
            check_log(fixed, PASSWORD, 1)
            print("PASS colon password: refused with a clear log, Web UI kept, "
                  "daemon login back after a valid password", flush=True)
        finally:
            for name in containers:
                docker("rm", "-f", name, check=False)
            for volume in volumes:
                docker("volume", "rm", volume, check=False)
            docker("volume", "rm", PREFIX, check=False)
            docker("network", "rm", PREFIX, check=False)

    # Last: the registry precondition immediately before push.
    check_registry(image)


if __name__ == "__main__":
    main()
