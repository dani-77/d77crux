#!/bin/bash
# Host-side test of d77crux-cache with a fake ports tree and a stub prt-get.
# Real signify (manifest and CRUX-style .signature files) and real sha256sum.
#   bash binpkg/tests/test-d77crux-cache.sh
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
tool=$here/../../d77crux-cache/d77crux-cache
w=$(mktemp -d); trap 'rm -rf "$w"' EXIT
fail=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }

mkdir -p "$w"/{bin,keys,state,rel/T,ports/core/foo,ports/core/bar,ports/opt/baz,ports/local/qux}
signify -G -n -p "$w/keys/rel.pub" -s "$w/keys/rel.sec"
for c in core opt; do signify -G -n -p "$w/keys/$c.pub" -s "$w/keys/$c.sec"; done

# Ports: Pkgfile + .signature in CRUX's format (signify -e over SHA256 tags).
port() {  # port COLL NAME VERSION RELEASE
    local d=$w/ports/$1/$2
    printf 'name=%s\nversion=%s\nrelease=%s\n' "$2" "$3" "$4" > "$d/Pkgfile"
    [[ -f $w/keys/$1.sec ]] || return 0
    (cd "$d" && sha256sum --tag Pkgfile > .sha && signify -S -e -s "$w/keys/$1.sec" -m .sha -x .signature && rm .sha)
}
port core foo 2 1; port core bar 3 1; port opt baz 5 1; port local qux 1 1
echo '# local change' >> "$w/ports/opt/baz/Pkgfile"      # edited after signing

# Release: archives for foo 2-1, bar 2-1, baz 5-1, qux 1-1.
mk() { printf 'archive %s\n' "$1" > "$w/rel/T/$1-$2-$3.pkg.tar.xz"; }
mk foo 2 1; mk bar 2 1; mk baz 5 1; mk qux 1 1
{
    printf 'format\td77crux-binpkg 1\ntag\tT\n'
    for e in "foo 2 1 core" "bar 2 1 core" "baz 5 1 opt" "qux 1 1 core"; do
        set -- $e; a=$1-$2-$3.pkg.tar.xz
        printf 'pkg\t%s\t%s\t%s\t%s\tcrux.ninja-iso\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$a" \
            "$1#$2-$3.pkg.tar.xz" "$(stat -c %s "$w/rel/T/$a")" "$(sha256sum "$w/rel/T/$a" | cut -d' ' -f1)"
    done
} > "$w/rel/T/manifest.txt"
signify -S -s "$w/keys/rel.sec" -m "$w/rel/T/manifest.txt" -x "$w/rel/T/manifest.txt.sig"

# Stub prt-get: "printf '%n\t%p\t%v\t%r\t%i\n'" from $w/inst (name status).
cat > "$w/bin/prt-get" <<EOF
#!/bin/bash
for d in $w/ports/*/*; do
    n=\${d##*/}; p=\${d%/*}; . \$d/Pkgfile
    i=\$(awk -v n=\$n '\$1==n{print \$2}' $w/inst); l=\$(awk -v n=\$n '\$1==n{print \$3}' $w/inst)
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' \$n \$p \$version \$release \${i:-no} \${l:-no}
done
EOF
chmod +x "$w/bin/prt-get"
printf 'foo diff\nbar diff\nbaz diff\nqux diff\n' > "$w/inst"

printf 'BASE_URL=file://%s/rel\nTAG=T\nPUBKEY=%s/keys/rel.pub\n' "$w" "$w" > "$w/conf"
printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\nPKGMK_COMPRESSION_MODE="xz"\n' > "$w/pkgmk.conf"
run() { PATH=$w/bin:$PATH PORTS=$w/ports PKGMK_CONF=$w/pkgmk.conf PORTS_KEYS=$w/keys STATE_DIR=$w/state \
        D77CRUX_CACHE_TEST=1 bash "$tool" -c "$w/conf" "$@"; }

out=$(run 2>&1) || true
check "foo cached"                   '[[ -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]] && grep -q "^cached .*foo" <<<"$out"'
check "bar skipped: version differs" 'grep -q "^skip-version .*bar" <<<"$out" && ! ls $w/ports/core/bar/*.pkg.tar.* 2>/dev/null'
check "baz skipped: Pkgfile edited"  'grep -q "^skip-modified .*baz" <<<"$out" && ! ls $w/ports/opt/baz/*.pkg.tar.* 2>/dev/null'
check "qux skipped: not official"    'grep -q "^skip-collection .*qux" <<<"$out"'

out=$(run 2>&1) || true
check "second run keeps foo"         '[[ -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]] && grep -q "^present .*foo" <<<"$out"'

printf 'foo yes\n' > "$w/inst"
out=$(run 2>&1) || true
check "installed foo: archive removed" '[[ ! -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]] && grep -q "^removed" <<<"$out"'

printf 'foo diff\n' > "$w/inst"
mk foo 2 1; echo tampered >> "$w/rel/T/foo-2-1.pkg.tar.xz"
out=$(run 2>&1) || true
check "altered archive refused"      '[[ ! -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]] && grep -q "^failed .*foo" <<<"$out"'

printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\n' > "$w/pkgmk.conf"
out=$(run 2>&1) && rc=0 || rc=$?
check "refuses gz compression"       '[[ $rc != 0 ]] && grep -q "PKGMK_COMPRESSION_MODE" <<<"$out"'
# --- prt-get locks ----------------------------------------------------------
mk foo 2 1
printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\nPKGMK_COMPRESSION_MODE="xz"\n' > "$w/pkgmk.conf"
printf 'foo diff yes\n' > "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "locked: no archive, binary reported" '[[ $rc == 0 && ! -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]] && grep -q "^locked .*foo .*binary available" <<<"$out" && grep -q "prt-get unlock foo" <<<"$out"'
printf 'bar diff yes\n' > "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "locked, no matching binary: no hint" 'grep -q "^skip-version .*bar" <<<"$out" && ! grep -q "Locked ports" <<<"$out"'

# --- global PKGMK_PACKAGE_DIR ----------------------------------------------
mk foo 2 1   # untampered again
mkdir -p "$w/pkgdir"
printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\nPKGMK_COMPRESSION_MODE="xz"\nPKGMK_PACKAGE_DIR=%s/pkgdir\n' "$w" > "$w/pkgmk.conf"
printf 'foo diff\nbar diff\nbaz diff\nqux diff\n' > "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "global dir: archive placed there"  '[[ $rc == 0 && -f $w/pkgdir/foo#2-1.pkg.tar.xz && ! -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]]'
echo "my own build" > "$w/pkgdir/qux#1-1.pkg.tar.xz"; printf 'qux diff\n' >> "$w/inst"
mkdir -p "$w/ports/core/quux"; port core quux 1 1; mk quux 1 1
printf 'pkg\tquux\t1\t1\tcore\tcrux.ninja-iso\tquux-1-1.pkg.tar.xz\tquux#1-1.pkg.tar.xz\t%s\t%s\n' \
    "$(stat -c %s "$w/rel/T/quux-1-1.pkg.tar.xz")" "$(sha256sum "$w/rel/T/quux-1-1.pkg.tar.xz" | cut -d' ' -f1)" >> "$w/rel/T/manifest.txt"
rm -f "$w/rel/T/manifest.txt.sig"; signify -S -s "$w/keys/rel.sec" -m "$w/rel/T/manifest.txt" -x "$w/rel/T/manifest.txt.sig"
echo "my own quux build" > "$w/pkgdir/quux#1-1.pkg.tar.xz"; printf 'quux diff\n' >> "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "global dir: foreign archive kept"  'grep -q "^skip-foreign .*quux" <<<"$out" && grep -qx "my own quux build" "$w/pkgdir/quux#1-1.pkg.tar.xz"'
printf 'foo yes\n' > "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "global dir: only own archives removed" '[[ ! -f $w/pkgdir/foo#2-1.pkg.tar.xz ]] && [[ -f $w/pkgdir/quux#1-1.pkg.tar.xz && -f $w/pkgdir/qux#1-1.pkg.tar.xz ]]'
printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\nPKGMK_COMPRESSION_MODE="xz"\nPKGMK_PACKAGE_DIR="$PWD/out"\n' > "$w/pkgmk.conf"
out=$(run 2>&1) && rc=0 || rc=$?
check "refuses a port-relative package dir" '[[ $rc != 0 ]] && grep -q "depends on the port directory" <<<"$out"'
printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\nPKGMK_COMPRESSION_MODE="xz"\nPKGMK_PACKAGE_DIR=/nonexistent/pkg\n' > "$w/pkgmk.conf"
out=$(run 2>&1) && rc=0 || rc=$?
check "refuses a missing package dir"     '[[ $rc != 0 ]] && grep -q "not an existing absolute directory" <<<"$out"'
printf 'export CFLAGS="-O2 -march=native -pipe"\nPKGMK_COMPRESSION_MODE="xz"\n' > "$w/pkgmk.conf"
out=$(run 2>&1) && rc=0 || rc=$?
check "refuses custom CFLAGS"        '[[ $rc != 0 ]] && grep -q "CFLAGS" <<<"$out"'
echo 'ACCEPT_GENERIC=yes' >> "$w/conf"
printf 'foo diff\n' > "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "ACCEPT_GENERIC=yes allows custom CFLAGS" '[[ $rc == 0 ]] && grep -q "ACCEPT_GENERIC=yes: placing generic" <<<"$out" && [[ -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]]'
sed -i '/^ACCEPT_GENERIC=/d' "$w/conf"

# --- channel pointer -----------------------------------------------------
printf 'export CFLAGS="-O2 -march=x86-64 -pipe"\nPKGMK_COMPRESSION_MODE="xz"\n' > "$w/pkgmk.conf"
mk foo 2 1   # restore the untampered archive the manifest describes
printf 'foo diff\n' > "$w/inst"   # earlier cases marked foo installed
chan() {  # chan PUBLISHED [MANIFEST_SHA]
    mkdir -p "$w/rel/C"
    printf 'format\td77crux-binpkg-channel 1\nseries\t3.8\narch\tx86_64\ntag\tT\nmanifest_sha256\t%s\npublished\t%s\n' \
        "${2:-$(sha256sum "$w/rel/T/manifest.txt" | cut -d' ' -f1)}" "$1" > "$w/rel/C/channel.txt"
    rm -f "$w/rel/C/channel.txt.sig"; signify -S -s "$w/keys/rel.sec" -m "$w/rel/C/channel.txt" -x "$w/rel/C/channel.txt.sig"
}
printf 'BASE_URL=file://%s/rel\nCHANNEL_TAG=C\nPUBKEY=%s/keys/rel.pub\n' "$w" "$w" > "$w/conf"
rm -f "$w/state/channel-published"
chan 2026-11-10T08:00:00Z
out=$(run 2>&1) && rc=0 || rc=$?
check "channel: follows the named snapshot" '[[ $rc == 0 ]] && [[ -f $w/ports/core/foo/foo#2-1.pkg.tar.xz ]]'
chan 2026-11-09T08:00:00Z
out=$(run 2>&1) && rc=0 || rc=$?
check "channel: older pointer refused"      '[[ $rc != 0 ]] && grep -q "older than" <<<"$out"'
chan 2026-11-11T08:00:00Z 0000000000000000000000000000000000000000000000000000000000000000
out=$(run 2>&1) && rc=0 || rc=$?
check "channel: manifest mismatch refused"  '[[ $rc != 0 ]] && grep -q "does not match the channel" <<<"$out"'
echo tamper >> "$w/rel/C/channel.txt"
out=$(run 2>&1) && rc=0 || rc=$?
check "channel: bad signature refused"      '[[ $rc != 0 ]] && grep -q "channel signature" <<<"$out"'

# --- extras: a second manifest for d77crux, contrib and portastrophe --------
for c in contrib d77crux; do signify -G -n -p "$w/keys/$c.pub" -s "$w/keys/$c.sec"; done
newport() { mkdir -p "$w/ports/$1/$2"; port "$@"; }
newport contrib app 1 1; newport contrib libdep 2 1; newport d77crux tool 1 1
newport opt extra 1 1; newport d77crux edited 1 1; newport core prov 2 1; newport opt py 3 1
rm -rf "$w/ports/local" "$w/ports/core/quux" "$w/ports/opt/baz"
mkdir -p "$w/in/packages" "$w/root/usr/lib"
xsign() { rm -f "$1.sig"; signify -S -s "$w/keys/rel.sec" -m "$1" -x "$1.sig"; }
# The manifest comes from make-extras-release.py, so both ends are tested.
python3 -I - "$w" <<'PY'
import hashlib, json, sys
from pathlib import Path
w = Path(sys.argv[1])
sha = lambda b: hashlib.sha256(b).hexdigest()
needs = {"app": [["libdep", "2-1", "usr/lib/libdep.so.2", ""], ["prov", "2-1", "usr/lib/libprov.so.1", "PROV_1.2"]],
         "tool": [["py", "3-1", "usr/lib/python3.12", ""]]}
out = {}
for coll, n, v in (("contrib", "app", "1-1"), ("contrib", "libdep", "2-1"), ("d77crux", "tool", "1-1"),
                   ("opt", "extra", "1-1"), ("d77crux", "edited", "1-1"), ("contrib", "hidden", "1-1")):
    file, data = f"{n}#{v}.pkg.tar.xz", f"extras {n}\n".encode()
    (w / "in/packages" / file).write_bytes(data)
    pkgfile = w / "ports" / coll / n / "Pkgfile"
    out[n] = {"state": "built", "offer": n != "hidden", "version": v, "collection": coll, "file": file,
              "sha256": sha(data), "needs": needs.get(n, []),
              "pkgfile_sha256": sha(pkgfile.read_bytes() if pkgfile.exists() else b"")}
(w / "in/packages.json").write_text(json.dumps({"format": "d77crux-extras 1", "iso_sha256": "0" * 64, "packages": out}))
PY
python3 -I "$here/../make-extras-release.py" --in "$w/in" --out "$w/rel" --tag X > /dev/null
xsign "$w/rel/X/manifest.txt"
xchan() {  # xchan PUBLISHED [FORMAT]
    mkdir -p "$w/rel/XC"
    printf 'format\t%s 1\ntag\tX\nmanifest_sha256\t%s\npublished\t%s\n' "${2:-d77crux-binpkg-extras-channel}" \
        "$(sha256sum "$w/rel/X/manifest.txt" | cut -d' ' -f1)" "$1" > "$w/rel/XC/channel.txt"
    xsign "$w/rel/XC/channel.txt"
}
# Same version-release, signed again after the binary was built.
echo '# changed without a bump' >> "$w/ports/d77crux/edited/Pkgfile"
(cd "$w/ports/d77crux/edited" && rm .signature && sha256sum --tag Pkgfile > .sha &&
    signify -S -e -s "$w/keys/d77crux.sec" -m .sha -x .signature && rm .sha)
sed -i '1a [[ $1 != quickdep ]] || { shift; for n; do [[ $n != app ]] || echo -n "libdep prov "; echo "$n"; done; exit 0; }' "$w/bin/prt-get"
export ROOT=$w/root
placed() { ls "$w"/ports/*/*/*.pkg.tar.xz 2>/dev/null | sed 's#.*/##' | sort | tr '\n' ' '; }
lib() { printf 'x\0%s\0y' "$2" > "$w/root/usr/lib/$1"; }
chan 2026-11-12T08:00:00Z
rm -f "$w"/ports/*/*/*.pkg.tar.xz "$w/state/placed"

printf 'foo diff\ntool diff\n' > "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "extras: not published, the snapshot still works" '[[ $rc == 0 && "$(placed)" == "foo#2-1.pkg.tar.xz " ]] && grep -q "going on without the extras" <<<"$out"'

echo "EXTRAS_CHANNEL_TAG=XC" >> "$w/conf"; xchan 2026-11-12T08:00:00Z
printf 'app diff\nlibdep yes\nprov yes\ntool diff\npy yes\nextra diff\nedited diff\nfoo diff\n' > "$w/inst"
lib libdep.so.2 ''; lib libprov.so.1 PROV_1.2; mkdir -p "$w/root/usr/lib/python3.12"
out=$(run -n 2>&1) && rc=0 || rc=$?
check "extras: -n places nothing" '[[ $rc == 0 && "$(placed)" == "foo#2-1.pkg.tar.xz " && ! -e $w/state/channel-published-extras ]] && grep -q "^would-cache .*app" <<<"$out"'
out=$(run 2>&1) && rc=0 || rc=$?
check "extras: contrib, d77crux and opt placed" '[[ $rc == 0 && "$(placed)" == "app#1-1.pkg.tar.xz extra#1-1.pkg.tar.xz foo#2-1.pkg.tar.xz tool#1-1.pkg.tar.xz " ]]'
check "extras: signed again without a bump, refused" 'grep -q "^skip-modified .*edited .*another Pkgfile" <<<"$out"'
check "extras: build-only package not offered" '! grep -q hidden "$w/rel/X/manifest.txt" && [[ ! -e $w/rel/X/hidden-1-1.pkg.tar.xz ]]'

lib libprov.so.1 PROV_1.20; rm -r "$w/root/usr/lib/python3.12"
out=$(run 2>&1) && rc=0 || rc=$?
check "libraries: missing symbol version refused" 'grep -q "^skip-libraries .*app .*PROV_1.2)" <<<"$out" && [[ "$(placed)" != *app* ]]'
check "libraries: another python refused"         'grep -q "^skip-libraries .*tool .*python3.12" <<<"$out"'
sed -i 's/^prov yes/prov diff/' "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "libraries: provider updated in the same sysup" 'grep -q "^cached .*app" <<<"$out"'
sed -i 's/^prov diff/prov diff yes/' "$w/inst"
out=$(run 2>&1) && rc=0 || rc=$?
check "libraries: provider locked at the old version" 'grep -q "^skip-libraries .*app" <<<"$out"'

rm -f "$w"/ports/*/*/*.pkg.tar.xz "$w/root/usr/lib/libdep.so.2"; lib libprov.so.1 PROV_1.2
printf 'app no\nlibdep no\nprov yes\nfoo diff\n' > "$w/inst"
out=$(run app 2>&1) && rc=0 || rc=$?
check "named port: placed with its missing dependency" '[[ $rc == 0 && "$(placed)" == "app#1-1.pkg.tar.xz libdep#2-1.pkg.tar.xz " ]]'
out=$(run tool 2>&1) && rc=0 || rc=$?
check "named port: earlier archives stay" '[[ "$(placed)" == *app#1-1*libdep#2-1* ]]'
lib libprov.so.1 OLD; printf 'app no\nlibdep yes\nprov diff\n' > "$w/inst"
out=$(run app 2>&1) && rc=0 || rc=$?
check "named port: outdated provider that depinst keeps" 'grep -q "^skip-libraries .*app" <<<"$out"'
printf 'app no\nlibdep yes\nprov no\n' > "$w/inst"; rm "$w/root/usr/lib/libprov.so.1"; lib libdep.so.2 ''
sed -i 's/libdep prov /libdep /' "$w/bin/prt-get"; rm -f "$w"/ports/*/*/*.pkg.tar.xz
out=$(run app 2>&1) && rc=0 || rc=$?
check "named port: undeclared library refused, with the way out" '[[ "$(placed)" == "" ]] && grep -q "^skip-libraries .*app" <<<"$out" && grep -qF "d77crux-cache prov app && prt-get depinst prov app" <<<"$out"'
out=$(run prov app 2>&1) && rc=0 || rc=$?
check "named port: undeclared library asked for as well" '[[ "$(placed)" == *app#1-1* ]] && ! grep -q "Some binaries" <<<"$out"'
out=$(run nosuch 2>&1) && rc=0 || rc=$?
check "named port: unknown name refused" '[[ $rc != 0 ]] && grep -q "no such port: nosuch" <<<"$out"'

rm -f "$w"/ports/*/*/*.pkg.tar.xz; printf 'foo diff\nextra diff\n' > "$w/inst"
only_foo='[[ $rc != 0 && "$(placed)" == "foo#2-1.pkg.tar.xz " ]]'
xchan 2026-11-11T08:00:00Z; out=$(run 2>&1) && rc=0 || rc=$?
check "extras: older pointer refused, snapshot kept" "$only_foo"' && grep -q "older than" <<<"$out"'
xchan 2026-11-13T08:00:00Z d77crux-binpkg-channel; out=$(run 2>&1) && rc=0 || rc=$?
check "extras: the snapshot channel is not accepted" "$only_foo"' && grep -q "unknown channel format" <<<"$out"'
xchan 2026-11-13T08:00:00Z; echo tamper >> "$w/rel/X/manifest.txt"; out=$(run 2>&1) && rc=0 || rc=$?
check "extras: altered manifest refused" "$only_foo"' && grep -q "manifest signature" <<<"$out"'
sed -i 's/^EXTRAS_CHANNEL_TAG=.*/EXTRAS_CHANNEL_TAG=/' "$w/conf"; out=$(run 2>&1) && rc=0 || rc=$?
check "extras: turned off in the configuration" '[[ $rc == 0 ]] && ! grep -q "without the extras" <<<"$out"'
echo x >> "$w/in/packages/app#1-1.pkg.tar.xz"
check "release: altered package refused" '! python3 -I "$here/../make-extras-release.py" --in "$w/in" --out "$w/rel" --tag Y >/dev/null 2>&1'

exit $fail
