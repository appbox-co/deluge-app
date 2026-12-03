#!/usr/bin/python3.12
"""Set the Appbox Deluge login from DELUGE_USERNAME and DELUGE_PASSWORD.

Usage: deluge-login.py <deluge config dir>

The credentials are read from the environment, never from arguments, so they
do not show up in process lists or in a traced shell command, and this script
never prints them.

- Web UI: stores the salted SHA-1 of DELUGE_PASSWORD in web.conf.
- Daemon: replaces the DELUGE_USERNAME entry in the auth file with
  "<username>:<password>:<level>" and keeps every other line, localclient
  included. The level is the one the old entry ended with, or 10 (admin).

Deluge's auth file holds one "username:password:level" entry per line with no
escaping, and Deluge strips whitespace from both ends of each field. It cannot
store a username or password that contains ":" or a line break, or that starts
or ends with whitespace: Deluge skips the line as malformed, or the stored
password no longer matches. For such credentials the script removes the user's
auth entry, still sets the Web UI password, explains why on stderr and exits 2.

Exit status: 0 when both logins are set, 2 when only the Web UI password was
set, 1 when the Web UI password could not be set.
"""
import hashlib
import os
import re
import sys
import tempfile

AUTH_LEVEL_ADMIN = 10


def log(message):
    print(f"[deluge-login] {message}", file=sys.stderr, flush=True)


def auth_field_problem(value):
    """Return why Deluge's auth file cannot hold value, or None."""
    if ":" in value:
        return "contains a colon (:)"
    if "\n" in value or "\r" in value:
        return "contains a line break"
    if value != value.strip():
        return "starts or ends with whitespace"
    return None


def set_web_password(config_dir, password):
    from deluge.config import Config

    try:
        config = Config("web.conf", config_dir=config_dir)
        salt = config["pwd_salt"]
    except (OSError, KeyError) as error:
        log(f"cannot read the Web UI config in {config_dir}: {type(error).__name__}")
        return False
    digest = hashlib.sha1()
    digest.update(salt.encode("utf-8"))
    digest.update(password.encode("utf-8"))
    config["pwd_sha1"] = digest.hexdigest()
    try:
        config.save()
    except OSError as error:
        log(f"cannot save the Web UI password: {type(error).__name__}")
        return False
    return True


def write_auth(config_dir, username, password):
    """Replace every auth line for username with one entry for password,
    keeping the numeric level of the last one; password None removes them."""
    path = os.path.join(config_dir, "auth")
    # Read lines the way Deluge does (universal newlines), keeping other
    # entries byte for byte.
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as auth:
            lines = auth.readlines()
        owner = os.stat(path)
    except FileNotFoundError:
        lines, owner = [], None

    kept = []
    level = AUTH_LEVEL_ADMIN
    for line in lines:
        fields = line.strip().split(":")
        if not fields[0].startswith("#") and fields[0].strip() == username:
            if len(fields) >= 3 and re.fullmatch(r"[0-9]+", fields[-1].strip()):
                level = int(fields[-1])
            continue
        kept.append(line if line.endswith("\n") else line + "\n")
    if password is not None:
        kept.append(f"{username}:{password}:{level}\n")

    handle, temp = tempfile.mkstemp(prefix=".auth.", dir=config_dir)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", errors="surrogateescape") as auth:
            auth.writelines(kept)
        if owner is not None:
            os.chown(temp, owner.st_uid, owner.st_gid)
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


def main():
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        log("usage: deluge-login.py <deluge config dir>")
        return 1
    config_dir = sys.argv[1]
    username = os.environ.get("DELUGE_USERNAME", "")
    password = os.environ.get("DELUGE_PASSWORD", "")
    if not username or not password:
        log("DELUGE_USERNAME or DELUGE_PASSWORD is empty; the login was not changed")
        return 1

    web_set = set_web_password(config_dir, password)

    for field, value in (("username", username), ("password", password)):
        problem = auth_field_problem(value)
        if problem is not None:
            write_auth(config_dir, username, None)
            log(f"The Deluge {field} {problem}, which Deluge's auth file cannot store. "
                "Daemon logins (the Deluge desktop client and apps that connect to "
                "the daemon) are off for this account. "
                + ("The Web UI password is set. " if web_set else "")
                + "To turn daemon logins back on, choose a Deluge password with no "
                "colon or line break and no whitespace at either end.")
            return 2 if web_set else 1

    write_auth(config_dir, username, password)
    return 0 if web_set else 1


if __name__ == "__main__":
    sys.exit(main())
