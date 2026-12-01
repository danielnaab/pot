"""pot phase 2, step 7: a root's closure image and its export, at build time (docs/reference/release.md).

  python3 image.py pin NAME < STREAM > PIN.json       the image's ID, layers and reference, from its stream
  python3 image.py check PIN.json LIST < STREAM       the image holds exactly what the root says (checks.pot-closure-image)
  python3 image.py bins LIST > BINS                   every program under a store path's bin/, one a line
  python3 image.py mirror ROOT.json OUT PATH...       copies of the store files the host reads or binds, under OUT

Standard library only; it runs in a Nix build, never on a host.
"""
import hashlib
import json
import os
import shutil
import sys
import tarfile


def stream_members(f):
    """The image's tar stream, read once: the config and the manifest kept, every layer's top-level names listed."""
    files, layers = {}, {}
    with tarfile.open(fileobj=f, mode="r|") as t:
        for m in t:
            if m.name.endswith("/layer.tar"):
                names = set()
                with tarfile.open(fileobj=t.extractfile(m), mode="r|") as lt:
                    for x in lt:
                        n = x.name[2:] if x.name.startswith("./") else x.name
                        n = n.strip("/")
                        if n and n != ".":
                            names.add(n)
                layers[m.name.split("/")[0]] = names
            elif m.name.endswith(".json"):
                files[m.name] = t.extractfile(m).read()
    return files, layers


def pin(name, f):
    files, _ = stream_members(f)
    manifest = json.loads(files["manifest.json"])[0]
    raw = files[manifest["Config"]]
    digest = hashlib.sha256(raw).hexdigest()
    if manifest["Config"] != f"{digest}.json":
        sys.exit(f"image.py: the config's name {manifest['Config']} is not its digest {digest}")
    config = json.loads(raw)
    return {"name": name, "id": f"sha256:{digest}", "layers": config["rootfs"]["diff_ids"],
            "ref": manifest["RepoTags"][0], "config": config.get("config")}


def check(pin_file, list_file, f):
    want = json.load(open(pin_file))
    files, layers = stream_members(f)
    manifest = json.loads(files["manifest.json"])[0]
    raw = files[manifest["Config"]]
    config = json.loads(raw)
    bad = []
    if "sha256:" + hashlib.sha256(raw).hexdigest() != want["id"]:
        bad.append("its ID is not the pinned one")
    if config["rootfs"]["diff_ids"] != want["layers"]:
        bad.append("its layers are not the pinned ones")
    if config.get("config") not in ({}, None):
        bad.append(f"it has a configuration: {sorted(config['config'])}")
    names = set().union(*layers.values())
    outside = sorted(n for n in names if not n.startswith("nix/store/")
                     and n not in ("nix", "nix/store", "pot", "pot/store-paths"))
    if outside:
        bad.append(f"it holds paths outside /nix/store but /pot/store-paths: {outside[:5]}")
    store = {"/nix/store/" + n.split("/")[2] for n in names
             if n.startswith("nix/store/") and len(n.split("/")) > 2 and n.split("/")[2]}
    listed = {line.strip() for line in open(list_file) if line.strip()}
    missing = sorted(listed - store)
    if missing:
        bad.append(f"{len(missing)} listed store paths are in no layer: {missing[:3]}")
    if bad:
        sys.exit("image.py check: " + "; ".join(bad))
    print(f"image.py check: {want['id']}, {len(want['layers'])} layers, {len(listed)} store paths, no configuration")


def bins(list_file):
    out = []
    for p in sorted(line.strip() for line in open(list_file) if line.strip()):
        b = os.path.join(p, "bin")
        if os.path.isdir(b):
            for n in sorted(os.listdir(b)):
                f = os.path.join(b, n)
                if os.path.isfile(f) and os.access(f, os.X_OK):
                    out.append(f)
    sys.stdout.write("".join(x + "\n" for x in out))


def store_strings(v, key=None):
    """The store paths a manifest names as a file's source (any `source` key) or as one of the root's files."""
    if isinstance(v, dict):
        for k, x in v.items():
            yield from store_strings(x, k)
    elif isinstance(v, list):
        for x in v:
            yield from store_strings(x, key)
    elif isinstance(v, str) and key in ("source", "caBundle", "releaseSigners", "edgeSigners") \
            and v.startswith("/nix/store/"):
        yield v


def mirror(root_json, out, extra):
    """Each store file the host reads or a run binds from the host, copied to OUT at its path below /nix/store (a
    folder whole, a link followed): the export's store/, which the core and the backend read in place of the store."""
    paths = set(extra) | set(store_strings(json.load(open(root_json))))
    for p in sorted(paths):
        if not os.path.lexists(p):
            continue   # a kit with no bin/
        dest = os.path.join(out, os.path.relpath(p, "/nix/store"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if os.path.isdir(p):
            shutil.copytree(p, dest, symlinks=True, dirs_exist_ok=True)
        else:
            shutil.copyfile(p, dest)
            os.chmod(dest, 0o555 if os.access(p, os.X_OK) else 0o444)


if __name__ == "__main__":
    verb, args = sys.argv[1], sys.argv[2:]
    if verb == "pin":
        json.dump(pin(args[0], sys.stdin.buffer), sys.stdout, indent=1, sort_keys=True)
    elif verb == "check":
        check(args[0], args[1], sys.stdin.buffer)
    elif verb == "bins":
        bins(args[0])
    elif verb == "mirror":
        mirror(args[0], args[1], args[2:])
    else:
        sys.exit(f"image.py: unknown verb {verb}")
