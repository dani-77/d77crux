<p align="center">
  <img src="logo.png?v=2" width="128" alt="d77crux logo">
</p>

<h1 align="center">d77crux</h1>

<p align="center">My own collection of CRUX ports — all working; check deps before <code>pkgmk</code>.</p>

---

Download the httpup file and the public key that verifies the ports, and drop them
in `/etc/ports/`:

```
wget https://raw.githubusercontent.com/dani-77/d77crux/master/d77crux.httpup
wget https://raw.githubusercontent.com/dani-77/d77crux/master/d77crux.pub
sudo mv d77crux.httpup d77crux.pub /etc/ports/
```

Add the collection to `prt-get`:

```
echo 'prtdir /usr/ports/d77crux' | sudo tee -a /etc/prt-get.conf
```

Fetch it, then use any of the ports:

```
sudo ports -u d77crux
```

### Ports that need another collection

`atg` depends on `quickshell`, which `qsd77` also needs for Quickshell shells. It is in the
[portastrophe](https://crux.nu/portdb/?a=repo&q=portastrophe) collection, as are
`matugen` and `dux-gop`, both optional for `atg`. Add it before installing them:

```
wget https://codeberg.org/jlngn/portastrophe/raw/branch/3.8/portastrophe.httpup
wget https://codeberg.org/jlngn/portastrophe/raw/branch/3.8/portastrophe.pub
sudo mv portastrophe.httpup portastrophe.pub /etc/ports/
echo 'prtdir /usr/ports/portastrophe' | sudo tee -a /etc/prt-get.conf
sudo ports -u portastrophe
```

## Not affiliated with the CRUX project.
