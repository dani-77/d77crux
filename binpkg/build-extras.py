#!/usr/bin/env python3
"""Build the ports of extras-packages.txt in a clean CRUX chroot.

  sudo binpkg/build-extras.py --iso ISO --ports DIR --chroot DIR --out DIR

DIR/{core,opt,xorg,contrib,portastrophe} are the ports trees; d77crux is this
checkout. The chroot is created from the ISO when the directory is empty, and
is never written to afterwards: builds happen in a layer beside it.

Every port must carry a signature that verifies against its collection's key,
before its Pkgfile is even read. pkgmk alone is not enough: it accepts a port
without a .signature and falls back to its .md5sum.

--out keeps the packages and packages.json between runs. A package is reused
only while its fingerprint stands: same ISO, same signed port, same build
configuration, same dependencies. A run that reaches --minutes stops cleanly
and the next one continues. Nothing here signs or publishes anything.

Exit status: 0 all built, or no more than --tolerate ports were not; 1 too many
were not; 3 stopped by --minutes.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OFFICIAL = ("core", "opt", "xorg", "contrib")
# prt-get order: the first collection that has the port wins.
COLLECTIONS = ("d77crux", "core", "opt", "xorg", "contrib", "portastrophe")
# Install targets that race under parallel make.
SERIAL = {"menumaker"}
# pkgmk's exit status when a source does not match the signature.
BAD_SIGNATURE = 10
# A source that GitLab generates from a tag, as pkgmk logs its download.
GITLAB_ARCHIVE = re.compile(
    r"Downloading '(https://[\w./-]+?)/-/archive/([\w.+-]+)/([\w.+-]+)\.tar\.(bz2|gz)'")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*")
# Generic x86-64, as CRUX's own binaries: never the build machine's CPU.
PKGMK_CONF = """\
export CFLAGS="-O2 -march=x86-64 -pipe"
export CXXFLAGS="${CFLAGS}"
export JOBS=${D77_JOBS:-1}
export MAKEFLAGS="-j $JOBS"
PKGMK_SOURCE_DIR=/var/cache/d77/distfiles
PKGMK_PACKAGE_DIR=/var/cache/d77/packages
PKGMK_WORK_DIR=/var/tmp/d77-work/$name
PKGMK_DOWNLOAD=yes
PKGMK_COMPRESSION_MODE=xz
"""
CHROOT_ENV = ["/usr/bin/env", "-i", "HOME=/root", "TERM=dumb", "LC_ALL=C",
              "PATH=/usr/sbin:/usr/bin:/sbin:/bin"]


def sh(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], check=True, **kw)


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def options():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--iso", type=Path, required=True)
    p.add_argument("--ports", type=Path, required=True)
    p.add_argument("--chroot", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--minutes", type=float, default=0,
                   help="stop starting builds after this long (0: no limit)")
    p.add_argument("--port-minutes", type=float, default=120,
                   help="a single port that takes longer than this fails")
    p.add_argument("--tolerate", type=int, default=0,
                   help="succeed with up to this many ports failed, refused or skipped")
    p.add_argument("--only", nargs="*", default=[],
                   help="build just these ports and what they need")
    p.add_argument("--plan", action="store_true", help="list what would be built")
    return p.parse_args()


def make_chroot(iso, root):
    """The complete ISO package set: every CRUX library, as Jaeger built it."""
    if (root / "var/lib/pkg/d77-iso").is_file():
        return (root / "var/lib/pkg/d77-iso").read_text().strip()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        sys.exit(f"{root} is neither empty nor a finished chroot")
    digest = sha256(iso)
    media = root / "media-iso"
    media.mkdir()
    sh("bsdtar", "-xf", iso, "-C", media)
    sh("tar", "-xJpf", media / "rootfs.tar.xz", "--numeric-owner", "-C", root)
    (root / "var/lib/pkg").mkdir(parents=True, exist_ok=True)
    (root / "var/lib/pkg/db").touch()
    have = installed(root)
    for collection in ("core", "opt", "xorg"):
        for package in sorted((media / "crux" / collection).glob("*.pkg.tar.*")):
            if package.name.split("#")[0] not in have:
                sh("chroot", root, "pkgadd", "-f",
                   f"/media-iso/crux/{collection}/{package.name}",
                   stdout=subprocess.DEVNULL)
    sh("chroot", root, "/sbin/ldconfig")
    shutil.rmtree(media)
    (root / "var/lib/pkg/d77-iso").write_text(digest + "\n")
    return digest


def installed(root):
    text = sh("chroot", root, "pkginfo", "-i", capture_output=True, text=True).stdout
    return dict(line.split() for line in text.splitlines())


def bind(src, dst, ro=False):
    dst.mkdir(parents=True, exist_ok=True)
    sh("mount", "--bind", src, dst)
    if ro:
        sh("mount", "-o", "remount,bind,ro", dst)


def read_list(path):
    wanted, build_only, ignored = [], set(), set()
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        if line[0] == "-":
            ignored.add(line[1:])
            continue
        entry = line.lstrip("~")
        wanted.append(entry)
        if line[0] == "~":
            build_only.add(entry.split("/")[-1])
    return wanted, build_only, ignored


class Ports:
    def __init__(self, root, trees, ignored):
        self.root, self.trees, self.ignored = root, trees, ignored

    def find(self, entry):
        tree, _, name = entry.rpartition("/")
        if not SAFE_NAME.fullmatch(name):
            sys.exit(f"Bad port name: {entry!r}")
        for t in [tree] if tree else COLLECTIONS:
            if (self.trees[t] / name / "Pkgfile").is_file():
                return t, self.trees[t] / name
        return None, None

    def verify(self, tree, directory):
        """Empty when the port is signed and untouched, otherwise the reason."""
        if not (directory / ".signature").is_file():
            return "no .signature"
        r = subprocess.run(
            ["chroot", str(self.root), "/bin/sh", "-c",
             'cd "$1" && exec signify -q -C -p "$2" -x .signature Pkgfile .footprint',
             "sh", f"/usr/ports/{tree}/{directory.name}", f"/etc/ports/{tree}.pub"],
            capture_output=True, text=True)
        return "" if r.returncode == 0 else f"signature: {(r.stderr + r.stdout).strip()}"

    def read(self, tree, directory):
        text = (directory / "Pkgfile").read_text(errors="replace")
        deps = re.search(r"^# Depends on:[ \t]*(.*)$", text, re.M)
        deps = deps.group(1).replace(",", " ").split() if deps else []
        # Sourced inside the chroot: a Pkgfile is shell code.
        version = sh("chroot", self.root, *CHROOT_ENV, "/bin/bash", "-c",
                     '. "$1" >/dev/null 2>&1; echo "$version-$release"', "sh",
                     f"/usr/ports/{tree}/{directory.name}/Pkgfile",
                     capture_output=True, text=True).stdout.strip()
        return [d for d in deps if d not in self.ignored], version


def footprint_missing(directory, package):
    """Files the port's .footprint promises and the package lacks: usually an
    optional feature that was silently left out of the build."""
    promised = {line.split("\t")[2].split(" -> ")[0].removesuffix(" (EMPTY)")
                for line in (directory / ".footprint").read_text().splitlines()
                if line.count("\t") >= 2 and not line.startswith("d")}
    listed = sh("bsdtar", "-tf", package, capture_output=True, text=True,
                env={**os.environ, "LC_ALL": "C.UTF-8"}).stdout
    return sorted(promised - set(listed.splitlines()))


def owners(root):
    """Path -> package, for every file of every installed package."""
    files = {}
    for block in (root / "var/lib/pkg/db").read_text(errors="replace").split("\n\n"):
        name, _, *paths = block.strip("\n").split("\n") if block.strip() else ("", "")
        for path in paths:
            if not path.endswith("/"):
                files[path] = name
    return files


def newest_versions(versions):
    """GLIBC_2.4 and GLIBC_2.38: a library that has the second has the first."""
    best = {}
    for v in versions:
        m = re.fullmatch(r"(.+?)_(\d+(?:\.\d+)*)", v)
        key, rank = (m[1], tuple(map(int, m[2].split(".")))) if m else (v, ())
        if key not in best or rank > best[key][0]:
            best[key] = (rank, v)
    return sorted(v for _, v in best.values())


def needs_of(root, name, files, owner):
    """What a package needs from others to run, as built here: [provider, path,
    symbol version or ""]. A machine whose libraries moved on (or lag behind)
    must not get this binary. The python directory is the same kind of tie."""
    elf, needs = [], set()
    for path in files:
        m = re.match(r"usr/lib/python3\.\d+/", path)
        if m and name != "python3":
            needs.add(("python3", m[0].rstrip("/"), ""))
        full = root / path
        if full.is_file() and not full.is_symlink():
            with open(full, "rb") as f:
                if f.read(4) == b"\x7fELF":
                    elf.append(path)
    for i in range(0, len(elf), 200):
        text = subprocess.run(["readelf", "-W", "-d", "-V", "--", *elf[i:i + 200]], cwd=root,
                              capture_output=True, text=True, errors="replace",
                              env={**os.environ, "LC_ALL": "C"}).stdout
        # readelf names each file only when it gets more than one.
        parts = re.split(r"^File: (.+)$", text, flags=re.M)[1:] or [elf[i], text]
        for path, body in zip(parts[::2], parts[1::2]):
            here = str(Path(path).parent)
            dirs = [d.replace("$ORIGIN", "/" + here).replace("${ORIGIN}", "/" + here)
                    for run in re.findall(r"\((?:RUNPATH|RPATH)\).*\[(.*)\]", body)
                    for d in run.split(":")]
            versions, lib = {}, None
            for m in re.finditer(r"Version: \d+  File: (\S+)|Name: (\S+)  Flags: \S+", body):
                if m[1]:
                    lib = m[1]
                elif lib:
                    versions.setdefault(lib, set()).add(m[2])
            for soname in re.findall(r"\(NEEDED\).*\[(.*)\]", body):
                for d in (*dirs, "/usr/lib", "/lib"):
                    lib = os.path.normpath(f"{d}/{soname}").lstrip("/")
                    if lib in owner:
                        break
                else:
                    continue
                if owner[lib] != name:
                    needs |= {(owner[lib], lib, v)
                              for v in newest_versions(versions.get(soname, ())) or [""]}
    return sorted(needs)


def rebuild_archives(log, distfiles):
    """GitLab keeps one archive per tag and may serve it under any extension:
    a .tar.bz2 address can answer with a gzip file. Make the archive from the
    tag instead, as GitLab does; pkgmk's signature check still decides."""
    changed = False
    for repo, ref, name, ext in set(GITLAB_ARCHIVE.findall(log.read_text(errors="replace"))):
        clone, file = distfiles / f"{name}.git", distfiles / f"{name}.tar.{ext}"
        pack = {"bz2": "bzip2 -9", "gz": "gzip -n"}[ext]
        r = subprocess.run(
            ["timeout", "600", "bash", "-e", "-o", "pipefail", "-c",
             'git clone -q --bare --depth 1 --branch "$2" "$1.git" "$3"\n'
             'git -C "$3" archive --format=tar --prefix="$4/" "$2" | ' + pack + ' > "$5.new"\n'
             'mv "$5.new" "$5"',
             "sh", repo, ref, str(clone), name, str(file)],
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL)
        changed |= r.returncode == 0
    return changed


def main():
    opt = options()
    if os.geteuid():
        sys.exit("Run with sudo.")
    # Private mount and PID namespaces: everything is cleaned up on any exit.
    if os.environ.get("D77_BUILD_NS") != "1":
        os.environ["D77_BUILD_NS"] = "1"
        os.execvp("unshare", ["unshare", "--mount", "--pid", "--fork", "--kill-child",
                              "--propagation", "private", sys.executable, "-u", *sys.argv])
    started = time.monotonic()
    root, out = opt.chroot.resolve(), opt.out.resolve()
    packages, logs = out / "packages", out / "logs"
    for d in (packages, logs):
        d.mkdir(parents=True, exist_ok=True)

    trees = {c: opt.ports.resolve() / c for c in (*OFFICIAL, "portastrophe")}
    trees["d77crux"] = HERE.parent
    for name, tree in trees.items():
        if not tree.is_dir():
            sys.exit(f"Missing ports tree: {tree}")

    iso = make_chroot(opt.iso, root)
    # Build on a throwaway layer, so every run starts from the ISO's packages.
    layer = root.with_name(root.name + ".layer")
    shutil.rmtree(layer, ignore_errors=True)
    for part in ("upper", "work", "merged"):
        (layer / part).mkdir(parents=True)
    sh("mount", "-t", "overlay", "overlay", "-o",
       f"lowerdir={root},upperdir={layer}/upper,workdir={layer}/work", layer / "merged")
    root = layer / "merged"
    for name, tree in trees.items():
        bind(tree, root / "usr/ports" / name, ro=True)
    bind(packages, root / "var/cache/d77/packages")
    distfiles = root / "var/cache/d77/distfiles"
    distfiles.mkdir(parents=True, exist_ok=True)
    (root / "var/tmp/d77-work").mkdir(parents=True, exist_ok=True)
    # CRUX's glib has no gettext files and glib-gettextize stops without this
    # directory. libdbusmenu-glib installs it, empty, but needs it to build.
    (root / "usr/share/glib-2.0/gettext").mkdir(parents=True, exist_ok=True)
    sh("mount", "-t", "proc", "proc", root / "proc")
    sh("mount", "--rbind", "/dev", root / "dev")
    sh("mount", "--rbind", "/sys", root / "sys")
    sh("cp", "-L", "/etc/resolv.conf", root / "etc/resolv.conf")
    # The official keys come with the ISO; the other two are pinned here.
    shutil.copy(HERE.parent / "d77crux.pub", root / "etc/ports/d77crux.pub")
    shutil.copy(HERE / "keys/portastrophe.pub", root / "etc/ports/portastrophe.pub")
    (root / "etc/pkgmk-d77.conf").write_text(PKGMK_CONF)

    wanted, build_only, ignored = read_list(HERE / "extras-packages.txt")
    if opt.only:
        listed = {e.split("/")[-1]: e for e in wanted}
        wanted = [listed.get(n, n) for n in opt.only]
    ports = Ports(root, trees, ignored)
    have = installed(root)
    order, info, status, visiting = [], {}, {}, set()

    def visit(entry, parent=None):
        name = entry.split("/")[-1]
        if name in info or name in status or name in have or name in visiting:
            return
        tree, directory = ports.find(entry)
        if not directory:
            if parent is None:
                status[name] = {"state": "failed", "because": "no such port"}
            else:
                print(f"note: {parent} depends on {name}, which has no port here")
            return
        problem = ports.verify(tree, directory)
        if problem:
            status[name] = {"state": "refused", "collection": tree, "because": problem}
            return
        visiting.add(name)
        deps, version = ports.read(tree, directory)
        for dep in deps:
            visit(dep, name)
        visiting.discard(name)
        # The signature covers the Pkgfile and every source. Optional libraries
        # that are not declared are not covered: the build order fixes those.
        # The install scripts are not signed by CRUX, so they are hashed here.
        parts = [iso, PKGMK_CONF, tree, name, sha256(directory / ".signature")]
        parts += [sha256(directory / s) for s in ("pre-install", "post-install")
                  if (directory / s).is_file()]
        parts += sorted(info[d]["fingerprint"] for d in deps if d in info)
        info[name] = {
            "collection": tree, "directory": directory, "version": version, "deps": deps,
            "fingerprint": hashlib.sha256("\n".join(parts).encode()).hexdigest()}
        order.append(name)

    for entry in wanted:
        visit(entry)

    index = out / "packages.json"
    before = json.loads(index.read_text())["packages"] if index.is_file() else {}

    def reusable(name):
        old = before.get(name, {})
        path = packages / old.get("file", "/")
        return (old.get("state") == "built" and path.is_file()
                and old["fingerprint"] == info[name]["fingerprint"]
                and old["sha256"] == sha256(path))

    keep = {name for name in order if reusable(name)}
    print(f"{len(order)} ports, {len(keep)} already built, {len(order) - len(keep)} to build:",
          " ".join(n for n in order if n not in keep) or "none")
    for name, s in status.items():
        print(f"{s['state'].upper()} {name}: {s['because']}")
    if opt.plan:
        return 1 if status else 0

    # Whatever no longer matches must not be mistaken for a finished package.
    files = {before[n]["file"] for n in keep}
    for path in packages.iterdir():
        if path.name not in files:
            path.unlink()

    def save():
        index.write_text(json.dumps(
            {"format": "d77crux-extras 1", "iso_sha256": iso, "partial": bool(opt.only),
             "packages": dict(sorted(status.items()))}, indent=1) + "\n")

    failed = {"failed", "refused", "skipped"}
    out_of_time = False
    for number, name in enumerate(order, 1):
        port = info[name]
        tag = f"[{number}/{len(order)}]"
        bad = [d for d in port["deps"] if status.get(d, {}).get("state") in failed]
        late = [d for d in port["deps"] if status.get(d, {}).get("state") == "pending"]
        minutes = (time.monotonic() - started) / 60
        if opt.minutes and minutes >= opt.minutes:
            out_of_time = True
        entry = status[name] = {
            "version": port["version"], "collection": port["collection"],
            "fingerprint": port["fingerprint"], "offer": name not in build_only}
        if bad:
            entry.update(state="skipped", because="needs " + " ".join(bad))
            print(f"{tag} SKIP {name}: {entry['because']}")
            save()
            continue
        if name not in keep and (out_of_time or late):
            entry["state"] = "pending"
            continue
        if late:
            # Its own package is good, but it cannot be installed yet.
            entry.update(before[name])
            continue

        file = f"{name}#{port['version']}.pkg.tar.xz"
        where = f"/usr/ports/{port['collection']}/{name}"
        clock = time.monotonic()
        problem = ""
        if name not in keep:
            # -if: a clean chroot does not link the same optional libraries as the
            #   machine the footprint was made on. Checked below.
            # -im: some ports still carry an old .md5sum; the signature, already
            #   required above, covers the sources with SHA256.
            command = ["timeout", "-k", "30", f"{opt.port_minutes * 60:.0f}", "chroot", str(root),
                       *CHROOT_ENV, f"D77_JOBS={1 if name in SERIAL else os.cpu_count()}",
                       "/bin/bash", "-c",
                       'cd "$1" && exec pkgmk -d -if -im -pk "$2" -cf /etc/pkgmk-d77.conf',
                       "sh", where, f"/etc/ports/{port['collection']}.pub"]
            for attempt in ("w", "a"):
                with open(logs / f"{name}.log", attempt) as log:
                    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log,
                                            stderr=subprocess.STDOUT)
                if (attempt == "a" or result.returncode != BAD_SIGNATURE
                        or not rebuild_archives(logs / f"{name}.log", distfiles)):
                    break
            if result.returncode == 124:
                problem = f"stopped after {opt.port_minutes:g} minutes"
            elif result.returncode or not (packages / file).is_file():
                problem = f"pkgmk exit {result.returncode}"
            # Disk is short on the runners and nothing needs these again.
            for leftover in (distfiles, root / "var/tmp/d77-work"):
                for path in leftover.iterdir():
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
        if not problem:
            with open(logs / f"{name}.install.log", "w") as log:
                def run(*cmd):
                    return subprocess.run(["chroot", str(root), *CHROOT_ENV, *cmd],
                                          stdin=subprocess.DEVNULL, stdout=log,
                                          stderr=subprocess.STDOUT).returncode
                if (port["directory"] / "pre-install").is_file():
                    run("/bin/sh", f"{where}/pre-install")
                if run("pkgadd", f"/var/cache/d77/packages/{file}"):
                    problem = "pkgadd failed"
                elif (port["directory"] / "post-install").is_file():
                    run("/bin/sh", f"{where}/post-install")
                run("/sbin/ldconfig")
        if problem:
            entry.update(state="failed", because=problem)
            (packages / file).unlink(missing_ok=True)
            print(f"{tag} FAILED {name} {port['version']}: {problem}")
        elif name in keep:
            entry.update(before[name], offer=entry["offer"])
            print(f"{tag} REUSED {name} {port['version']}")
        else:
            entry.update(
                state="built", file=file, size=(packages / file).stat().st_size,
                sha256=sha256(packages / file), seconds=round(time.monotonic() - clock),
                missing=footprint_missing(port["directory"], packages / file))
            print(f"{tag} BUILT {name} {port['version']} ({entry['seconds']} s)")
        save()

    # Read from the finished system, where every library is in place.
    owner, have = owners(root), installed(root)
    files_of = {}
    for path, name in owner.items():
        files_of.setdefault(name, []).append(path)
    for name, entry in status.items():
        if entry["state"] == "built":
            entry["pkgfile_sha256"] = sha256(info[name]["directory"] / "Pkgfile")
            entry["needs"] = [[provider, have[provider], path, version] for provider, path, version
                              in needs_of(root, name, files_of.get(name, ()), owner)]
    save()

    by = {}
    for name, s in status.items():
        by.setdefault(s["state"], []).append(name)
    for state in ("failed", "refused", "skipped", "pending"):
        if state in by:
            print(f"{state}: {' '.join(sorted(by[state]))}")
    print(f"{len(by.get('built', []))} packages ready in {packages}")
    if sum(len(by.get(state, ())) for state in failed) > opt.tolerate:
        return 1
    return 3 if "pending" in by else 0


if __name__ == "__main__":
    sys.exit(main())
