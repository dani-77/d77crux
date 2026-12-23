#!/usr/bin/env python3
"""Turn the output of build-extras.py into a release directory.

    make-extras-release.py --in DIR --out DIR --tag TAG [--withhold N]

Checks every offered package against packages.json, copies it under its public
asset name (no '#', as make-binrepo.py) and writes OUT/TAG/manifest.txt. It
runs no port code, so it can share a job with the signing key. Sign the
manifest afterwards with signify; d77crux-cache reads it.

Up to N ports (default 0) may be left out because they did not build, or lack
files of their footprint: machines compile those, as if there were no binary.
Their names go to OUT/withheld.txt. More than N looks like a broken build, and
is refused. A partial or unfinished build is always refused.

Manifest lines, tab-separated:
  pkg   name version release collection origin asset crux_file size sha256 pkgfile_sha256
  need  name provider version-release path [symbol-version]
"""
import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
DIGEST = re.compile(r"[0-9a-f]{64}")
# A path of the system, and a symbol version: no tabs, spaces or "..".
PATH = re.compile(r"(?!.*\.\.)[A-Za-z0-9_][A-Za-z0-9_.+@/-]*")
SYMBOL = re.compile(r"[A-Za-z0-9_.+@-]*")
COLLECTIONS = {"core", "opt", "xorg", "contrib", "d77crux", "portastrophe"}


def must(value, pattern, what):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        sys.exit(f"bad {what}: {value!r}")
    return value


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--in", dest="source", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--withhold", type=int, default=0)
    p.add_argument("--series", default="3.8")
    p.add_argument("--arch", default="x86_64")
    a = p.parse_args()
    must(a.tag, WORD, "tag")

    index = json.loads((a.source / "packages.json").read_text())
    if index.get("format") != "d77crux-extras 1":
        sys.exit("packages.json: unknown format")
    pending = [n for n, e in index["packages"].items() if e["state"] == "pending"]
    if index.get("partial") or pending:
        sys.exit(f"not a complete build: {' '.join(sorted(pending)) or 'only some ports were asked for'}")
    withheld = {}
    for name, e in sorted(index["packages"].items()):
        must(name, WORD, "name")
        if e["state"] != "built":
            withheld[name] = f"{e['state']}: {e.get('because', '')}"
        elif e["offer"] and e.get("missing"):
            withheld[name] = f"built without {len(e['missing'])} files of its footprint"
    if len(withheld) > a.withhold:
        sys.exit(f"{len(withheld)} ports have no good package, at most {a.withhold} may be left out: "
                 + " ".join(withheld))

    dest = a.out / a.tag
    dest.mkdir(parents=True, exist_ok=False)
    lines = ["format\td77crux-binpkg-extras 1", f"tag\t{a.tag}", f"series\t{a.series}",
             f"arch\t{a.arch}", f"iso_sha256\t{must(index['iso_sha256'], DIGEST, 'ISO digest')}"]
    count = 0
    for name, e in sorted(index["packages"].items()):
        if name in withheld or not e["offer"]:
            continue
        version, _, release = must(e["version"], WORD, "version").rpartition("-")
        if e["collection"] not in COLLECTIONS or not version or not release.isdigit():
            sys.exit(f"bad entry: {name}")
        file = f"{name}#{version}-{release}.pkg.tar.xz"
        if e["file"] != file:
            sys.exit(f"bad file name for {name}: {e['file']!r}")
        data = (a.source / "packages" / file).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != e["sha256"]:
            sys.exit(f"{file} is not the package that was built")
        asset = file.replace("#", "-")
        if (dest / asset).exists():
            sys.exit(f"two packages want the asset name {asset}")
        shutil.copyfile(a.source / "packages" / file, dest / asset)
        lines.append("\t".join(["pkg", name, version, release, e["collection"], "d77crux-ci", asset,
                                file, str(len(data)), digest,
                                must(e["pkgfile_sha256"], DIGEST, "Pkgfile digest")]))
        for provider, built_with, path, symbol in e["needs"]:
            lines.append("\t".join(["need", name, must(provider, WORD, "provider"),
                                    must(built_with, WORD, "version"), must(path, PATH, "path"),
                                    must(symbol, SYMBOL, "symbol version")]))
        count += 1
    (dest / "manifest.txt").write_text("\n".join(lines) + "\n")
    (a.out / "withheld.txt").write_text(
        "".join(f"{name}\t{' '.join(why.split())}\n" for name, why in withheld.items()))
    print(f"{count} packages in {dest}, {len(withheld)} withheld")


if __name__ == "__main__":
    main()
