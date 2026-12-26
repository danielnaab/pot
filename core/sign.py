"""git.sign's checks on a buffer (docs/reference/pot.md#gitsign): what the broker reads in what a run asks it to
sign, before it runs anything, and the commit id the signed object will have. The standard library only; no I/O.

A buffer is signed only when it is a commit object as git writes one to be signed: the headers `tree`, `parent`*,
`author`, `committer`, in that order, one line each, then a blank line and the message; no signature header (`gpgsig`,
`gpgsig-sha256`), no `encoding` (git writes none for UTF-8; with one, git log and %(trailers) re-encode the message
before they read it, so its trailer as readers see it is not the bytes the host checked: review of PR #59, finding 1)
and no other header (a merge's `mergetag`, a tag's `object`); at most MAX_BUFFER bytes. git inserts the signature at the header's end, so the signed object, and its id, follow from the
buffer and the signature alone (signed_object, object_id)."""
import hashlib
import re

MAX_BUFFER = 1 << 20        # bytes: a commit object larger than this is refused
MAX_SIGNS = 1000            # signatures a run may have, by default (a rebase of a long branch fits)
MAX_REFUSALS = 100          # refused requests a run may make, by default: then every request is busy
MAX_CONNECTIONS = 4         # sign connections open at once, by default (each may hold a request's line)
SSH_KEY_TYPES = ("ssh-", "ecdsa-sha2-", "sk-ssh-", "sk-ecdsa-sha2-")    # a public key's first word: a key, not a path
NAMESPACE = "git"           # ssh-keygen -Y sign -n: the only one signed
HEXLEN = {40: "sha1", 64: "sha256"}
SIG_HEADER = {"sha1": "gpgsig", "sha256": "gpgsig-sha256"}     # git's gpg_sig_headers, by the repository's algorithm
IDENT = re.compile(rb"([^<>\n]*) <([^<>\n]*)> ([0-9]+) ([+-][0-9]{4})")
ORDER = ("tree", "parent", "author", "committer")
CRUD = ".,:;<>\"\\'"           # with every byte up to space: what git strips at a name's or email's ends (ident.c)


class Refused(ValueError):
    """Why a buffer is not signed; its str is one line for the run and its denials."""


def parse_commit(buf):
    """BUF (bytes) as {tree, parents, author, committer: {name, email, raw}, message, algo}, or Refused."""
    if len(buf) > MAX_BUFFER:
        raise Refused("the run asked to sign a buffer over 1 MiB")
    head, sep, message = buf.partition(b"\n\n")
    if not sep or b"\0" in head:
        raise Refused("the run asked to sign something other than a commit object")
    lines = head.split(b"\n")
    for ln in lines:
        k = ln.split(b" ", 1)[0]
        if k in (b"gpgsig", b"gpgsig-sha256"):
            raise Refused("the commit already holds a signature")
    keys = [ln.partition(b" ")[0].decode("ascii", "replace") for ln in lines]
    if keys[0] != "tree":
        raise Refused("the run asked to sign something other than a commit object")
    if "encoding" in keys:
        raise Refused("the commit names an encoding: pot signs UTF-8 messages only")
    for k, ln in zip(keys, lines):
        if k not in ORDER:
            if re.fullmatch(r"[a-z][a-z0-9-]*", k) and b" " in ln:
                raise Refused(f"the commit has a header pot does not sign: {k[:40]}")
            raise Refused("the run asked to sign something other than a commit object")
    if not re.fullmatch(r"tree,(parent,)*author,committer,", "".join(k + "," for k in keys)):
        raise Refused("the run asked to sign something other than a commit object")
    out = {"parents": [], "message": message}
    for key, ln in zip(keys, lines):
        v = ln.partition(b" ")[2]
        if key in ("tree", "parent"):
            h = v.decode("ascii", "replace")
            if not re.fullmatch(r"[0-9a-f]+", h) or len(h) not in HEXLEN or (key == "parent" and len(h) != len(out["tree"])):
                raise Refused("the run asked to sign something other than a commit object")
            if key == "tree":
                out["tree"], out["algo"] = h, HEXLEN[len(h)]
            else:
                out["parents"].append(h)
        elif key in ("author", "committer"):
            m = IDENT.fullmatch(v)
            if not m:
                raise Refused("the run asked to sign something other than a commit object")
            out[key] = {"name": m.group(1).decode("utf-8", "replace"), "email": m.group(2).decode("utf-8", "replace"),
                        "raw": v}
    return out


def as_git_writes(s):
    """S as git writes a name or an email into an ident line (ident.c's strbuf_addstr_without_crud): crud (every
    character up to space, and . , : ; < > " \\ ') dropped at both ends, then every newline, < and > inside."""
    crud = lambda c: ord(c) <= 32 or c in CRUD
    i, j = 0, len(s)
    while i < j and crud(s[i]):
        i += 1
    while j > i and crud(s[j - 1]):
        j -= 1
    return "".join(c for c in s[i:j] if c not in "\n<>")


def committer_is(commit, name, email):
    """Whether the commit's committer is NAME <EMAIL>, as git writes that identity (as_git_writes)."""
    c = commit["committer"]
    return c["name"] == as_git_writes(name) and c["email"] == as_git_writes(email)


def first_trailer(parsed, key):
    """The first value of KEY (git compares trailer keys without case) in `git interpret-trailers --parse`'s output."""
    for ln in parsed.splitlines():
        k, sep, v = ln.partition(":")
        if sep and k.strip().lower() == key.lower():
            return v.strip()
    return None


def signed_object(buf, sig, algo):
    """The commit object git writes for BUF signed with SIG: SIG's lines as one header at the header's end (before the
    blank line), named for the repository's algorithm, each line after the first indented one space (commit.c's
    add_header_signature)."""
    i = buf.index(b"\n\n") + 1
    lines = sig.split(b"\n")
    if lines and lines[-1] == b"":
        lines = lines[:-1]
        tail = b"\n"
    else:
        tail = b""
    ins = SIG_HEADER[algo].encode() + b" " + b"\n ".join(lines) + tail
    return buf[:i] + ins + buf[i:]


def object_id(obj, algo):
    """git's id of the commit object OBJ (bytes) under ALGO."""
    return hashlib.new(algo, b"commit %d\0" % len(obj) + obj).hexdigest()
