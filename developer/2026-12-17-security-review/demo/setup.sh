#!/bin/sh
# Runs inside the demo server: a test authority, an administrator, and two repositories.
set -eu
until systemctl is-system-running 2>/dev/null | grep -qE 'running|degraded'; do sleep 0.2; done

# The authority must be set before Apache starts for the first time. Nothing asks Let's Encrypt.
mkdir /srv/authority
cat > /etc/httpd/conf.d/00-authority.conf <<'CONF'
MDCertificateAuthority https://localhost:14000/dir
MDCACertificateFile /srv/authority/ca.crt
CONF
cat > /etc/systemd/system/authority.service <<'UNIT'
[Service]
Environment=PYTHONPATH=/src/tests/linux PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/venv/bin/python -c "import signal, pathlib, authority; a = authority.Authority(pathlib.Path('/srv/authority')); a.issue_seconds = 7; a.start(); signal.pause()"
UNIT
systemctl daemon-reload
systemctl start authority.service
until curl -sk https://localhost:14000/dir >/dev/null; do sleep 0.2; done

# The old version, as the command `deploy-1.1.0`.
cat > /usr/local/bin/deploy-1.1.0 <<'OLD'
#!/bin/sh
PYTHONPATH=/opt/old/src exec /opt/venv/bin/python -W ignore -m deploy.cli "$@"
OLD
# What a visitor sees. There is no DNS here.
cat > /usr/local/bin/visit <<'VISIT'
#!/bin/sh
curl -sk -o /tmp/answer -w '%{http_code} ' --connect-to ::127.0.0.1: "$1"; echo "$(head -c 200 /tmp/answer | head -1)"
VISIT
chmod 755 /usr/local/bin/deploy-1.1.0 /usr/local/bin/visit

useradd -m kris
chmod 755 /home/kris
sudo -u kris sh -eu <<'REPOSITORIES'
cd; mkdir Source; cd Source
git config --global user.name Kris; git config --global user.email kris@example.net
git config --global init.defaultBranch main
mkdir blog; cd blog; git init -q
echo '<h1>My blog</h1>' > index.html; mkdir pictures; echo cat > pictures/cat.txt
echo 'PASSWORD=hunter2' > .env
git add -A; git commit -qm 'My blog'; cd ..
mkdir wiki; cd wiki; git init -q
cat > go.mod <<'MOD'
module wiki

go 1.21
MOD
cat > main.go <<'GO'
package main

import (
	"fmt"
	"net/http"
	"os"
)

// /try writes a file, and lists a directory: what can somebody do who broke into this site?
func try(w http.ResponseWriter, r *http.Request) {
	path := r.URL.Query().Get("path")
	err := os.WriteFile(path+"/wiki-was-here", []byte("x"), 0o600)
	fmt.Fprintf(w, "write to %s: %v. ", path, err)
	entries, err := os.ReadDir(path)
	fmt.Fprintf(w, "sees %d entries, %v\n", len(entries), err)
}

func main() {
	http.HandleFunc("/try", try)
	http.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintf(w, "Wiki page %s\n", r.URL.Path)
	})
	http.ListenAndServe("127.0.0.1:3001", nil)
}
GO
git add -A; git commit -qm 'My wiki'
REPOSITORIES
echo "The demo server is ready."
