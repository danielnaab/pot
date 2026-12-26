"""pot's shims inside a run: `shim.py workmux ARGS` (status.relay), `shim.py ssh ARGS` (git.fetch's
GIT_SSH_COMMAND) and `shim.py sign ARGS` (git.sign's pot-sign, git's gpg.ssh.program). Each talks to the host broker
over its socket in the run's folder (/run/pot); the broker decides."""
import base64
import json
import os
import socket
import sys
import threading

mode, argv = sys.argv[1], sys.argv[2:]
ctx = os.environ.get("POT", "run")
if mode == "sign":
    # git calls its ssh signer as `ssh-keygen -Y sign -n NAMESPACE -f KEYFILE [-U] BUFFER` and reads BUFFER.sig; the
    # key file is git's own copy of the public key (key::), which the host's binding already names
    opts, i = {}, 0
    while i < len(argv) - 1 and argv[i].startswith("-"):
        if argv[i] == "-U":
            i += 1
            continue
        opts[argv[i]] = argv[i + 1]
        i += 2
    if opts.get("-Y") != "sign" or i != len(argv) - 1:
        print(f"pot ({ctx}): pot-sign only signs (git's -Y sign): verify signatures on the host", file=sys.stderr)
        sys.exit(1)
    target = argv[-1]
sock = socket.socket(socket.AF_UNIX)
# the run's folder: /run/pot (bubblewrap), or the folder POT_POLICY names (Seatbelt, which has no mounts)
run = os.path.dirname(os.environ.get("POT_POLICY") or "/run/pot/policy.json")
path = os.path.join(run, {"workmux": "relay.sock", "ssh": "git.sock", "sign": "sign.sock"}[mode])
try:
    sock.connect(path)
except OSError:
    print(f"pot ({ctx}): {mode}: the host relay is not running", file=sys.stderr)
    sys.exit({"workmux": 0, "ssh": 128}.get(mode, 1))
f = sock.makefile("rb")
if mode == "sign":
    with open(target, "rb") as b:
        data = b.read()
    try:
        sock.sendall(json.dumps({"namespace": opts.get("-n", ""), "buffer": base64.b64encode(data).decode()}).encode() + b"\n")
    except OSError:
        pass    # the broker answered before it read it all (a buffer over its limit): its line says why
    line = f.readline().decode(errors="replace").rstrip("\n")
    if not line.startswith("OK "):
        print(f"pot ({ctx}): {line[4:] or 'the host signer refused'}", file=sys.stderr)
        sys.exit(1)
    with open(target + ".sig", "wb") as out:
        out.write(base64.b64decode(line[3:]))
    sys.exit(0)
if mode == "workmux":
    sock.sendall(json.dumps(argv).encode() + b"\n")
    f.readline()
    sys.exit(0)
sock.sendall(json.dumps({"argv": argv, "protocol": os.environ.get("GIT_PROTOCOL", "")}).encode() + b"\n")
line = f.readline().decode(errors="replace").rstrip("\n")
if line != "OK":
    print(f"pot ({ctx}): {line[4:] or 'the git broker refused'}", file=sys.stderr)
    sys.exit(128)


def up():
    while data := os.read(0, 65536):
        sock.sendall(data)
    sock.shutdown(socket.SHUT_WR)


threading.Thread(target=up, daemon=True).start()
while data := f.read1(65536):
    os.write(1, data)
