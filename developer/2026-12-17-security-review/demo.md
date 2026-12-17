# Demo: deploy 2.0.0

A server with version 1.1.0 is upgraded to 2.0.0. Then you try what is new, and what happens when
something goes wrong. It takes about 20 minutes.

The server is a container on your computer, with a real systemd, Apache and Go compiler. It has no
network. A test authority issues the certificates, and takes seven seconds for each. Nothing
contacts Let's Encrypt, GitHub or your servers.

## Start

You need Podman and a checkout of this repository with its history. In its main directory:

```sh
sh developer/2026-12-17-security-review/demo/start.sh
podman exec -it deploy-demo bash
```

The first run downloads Fedora packages. All other commands belong into the shell of the container,
where you are root. `visit` shows the status and the first line that a visitor gets. `deploy-1.1.0`
is the old version. There is a user `kris` with two repositories, `blog` and `wiki`.

## 1. A Server With Version 1.1.0

```sh
cd /root
deploy-1.1.0 bootstrap-apache
systemctl start httpd
deploy-1.1.0 create static blog --hostname blog.example.net --source-type local_git \
  --source /home/kris/Source/blog --username blog
deploy-1.1.0 create go wiki --hostname wiki.example.net --source-type local_git \
  --source /home/kris/Source/wiki --username wiki --upstream-port 3001
sleep 10; deploy-1.1.0 restart blog
```

The wiki has a page `/try`, which does what somebody could do who broke into it:

```sh
visit https://blog.example.net/
visit https://wiki.example.net/.env
visit "https://wiki.example.net/try?path=/home/kris"
```

Expected: `200` three times. The wiki gets requests for hidden files, and sees 5 entries in the home
of `kris`.

## 2. Upgrade

These are the steps of [the changelog](../../CHANGELOG.md). The first command fails on purpose:

```sh
deploy bootstrap-apache
apachectl configtest
deploy --configtest /root/upgrade bootstrap-apache --admin-email kris@demo.arpa
diff /etc/httpd/conf.d/macros.conf /root/upgrade/etc/httpd/conf.d/macros.conf | less -FX
deploy bootstrap-apache --admin-email kris@demo.arpa
apachectl configtest
systemctl restart httpd
deploy restart blog
deploy restart wiki
deploy show projects
```

Expected: the error asks for your address. Each `restart` takes less than a second. Now limit the
old `go` site:

```sh
deploy --configtest /root/limits restart wiki --confine
diff /etc/systemd/system/wiki.service /root/limits/etc/systemd/system/wiki.service
deploy restart wiki --confine
sleep 1
visit https://wiki.example.net/.env
visit "https://wiki.example.net/try?path=/home/kris"
visit "https://wiki.example.net/try?path=/etc"
visit "https://wiki.example.net/try?path=/home/wiki"
```

Expected: `403`; then `no such file or directory`, `read-only file system`, and a successful write
in its own home.

## 3. A New Site And Its Certificate

```sh
time deploy create static shop --hostname shop.example.net --source-type local_git \
  --source /home/kris/Source/blog --username shop
echo | openssl s_client -connect localhost:443 -servername shop.example.net 2>/dev/null |
  openssl x509 -noout -ext subjectAltName
visit https://shop.example.net/
visit https://shop.example.net/.git/config
visit https://shop.example.net/pictures/
```

Expected: `create` waits about ten seconds and ends with "The certificate is ready, and Apache uses
it." The certificate has `shop.example.net`. Then `200`, `403`, `403`.

A site with a wrong DNS entry, and its removal:

```sh
curl -s -d '{"host":"typo.example.net."}' http://localhost:8055/set-servfail
deploy create redirect typo --hostname typo.example.net --to-hostname shop.example.net
deploy delete typo
```

Expected: after some seconds, a warning that names `typo.example.net`, the reason and the next step.

Press Ctrl-C while `deploy` waits. Here `timeout` does it for you:

```sh
timeout --signal=INT 4 deploy create redirect club --hostname club.example.net \
  --to-hostname blog.example.net
sleep 10
deploy restart club
visit https://club.example.net/
```

Expected: "The change is complete: site club is set up and stays". After the `restart`, it has its
certificate. The answer is `301`.

## 4. What Is Refused

```sh
deploy create redirect second --hostname shop.example.net --to-hostname blog.example.net
deploy create static secret --hostname secret.example.net --source-type git \
  --source https://ghp_abc123@github.com/kris/secret.git --username secret
deploy --json create redirect shop --hostname x.example.net --to-hostname blog.example.net
curl -sk 'https://localhost/server-status?auto' | head -2
visit https://shop.example.net/server-status
```

Expected: three errors that say what to do instead, none with the token. The third is also JSON.
The server sees its status page, and a visitor gets `404`.

## 5. A Mistake In Apache's Configuration

```sh
echo 'Nonsense on' > /etc/httpd/conf.d/mistake.conf
deploy restart shop
visit https://shop.example.net/
cat /etc/motd.d/deploy-action-needed
journalctl -t deploy --no-pager | tail -3
deploy show projects
```

Expected: the command fails and names the file and the line. The site still answers `200`. The notice
is in the message of the day, in the system log and below the next command. Correct the mistake:

```sh
rm /etc/httpd/conf.d/mistake.conf
deploy restart shop
deploy show projects
```

Expected: the notice is gone.

## 6. Two Commands At Once

```sh
deploy create redirect news --hostname news.example.net --to-hostname blog.example.net &
sleep 2
deploy restart blog
wait
```

Expected: the second command names the first one and waits for it. Both succeed.

## 7. Somebody Breaks Into A Site

The attacker replaces the checkout with a link to files that only root and Apache can read:

```sh
mkdir /srv/private
echo 'the diary of root' > /srv/private/diary.txt
chown root:apache /srv/private/diary.txt
chmod 640 /srv/private/diary.txt
sudo -u shop sh -c 'mv ~/checkout ~/old; ln -s /srv/private ~/checkout'
visit https://shop.example.net/diary.txt
deploy delete shop
ls -l /srv/private /var/backups/deploy
id shop
```

Expected: `403`. `delete` takes about ten seconds and warns about the link. It does not touch
`/srv/private` and prints no command that would. The backup can be read only by root.

## 8. Delete And Restore

```sh
echo 'my own data' > /home/blog/checkout/guestbook.txt
chown blog:blog /home/blog/checkout/guestbook.txt
deploy delete blog
archive=$(ls /var/backups/deploy/blog-*)
tar -xzOf "$archive" etc/projects/blog
deploy create static blog --hostname blog.example.net --source-type local_git \
  --source /home/kris/Source/blog --username blog
mkdir -m 0700 /root/restore
tar -C /root/restore -xpzf "$archive"
diff -rq --no-dereference -x .git /root/restore/home/blog /home/blog | grep '^Only in /root'
cp -a --no-preserve=context /root/restore/home/blog/checkout/guestbook.txt /home/blog/checkout/
visit https://blog.example.net/guestbook.txt
```

Expected: the backup contains the checkout, so the last answer is `200 my own data`.

## 9. Export And Import

```sh
echo 'Use RedirectVHost old.example.net blog.example.net' > lines.conf
deploy create custom old --hostname old.example.net --config-file lines.conf
deploy export old
deploy export old
deploy delete old
deploy import old < /dev/null
deploy import old --accept-fragment
visit https://old.example.net/
```

Expected: the second `export` refuses to overwrite the files. The first `import` shows the Apache
lines and stops. In a terminal without `< /dev/null`, it asks. The last answer is `301`.

## Clean Up

Leave the container with `exit`. This removes it with all its data, so you can start again:

```sh
podman rm --force --volumes deploy-demo
```

## Only On A Real Server

These steps **await verification by the operator**:

| What | Why not here | How |
|---|---|---|
| A certificate of Let's Encrypt | needs a public name and port 80 | Create the first new site on the server. `create` must end with "The certificate is ready". [T-25](reports/T-25.md#first-site-on-a-real-server) says what to look at if not. |
| SELinux in enforcing mode, also with `restart --confine` | the container shares the kernel of its host | After each step above: `ausearch -m AVC -ts recent` must not name `httpd` or your site. |
| Private repositories with a deploy key | needs a GitHub account | [Private Repositories](../../docs/04-site-types.md#private-repositories) |
| `wsgi` sites with packages from the internet | no network here | `deploy restart <name>`, then `deploy update <name>` on an existing site |
| The mail to `root`, and the message of the day at an SSH login | no mail server and no SSH here | Step 5 on a server where nobody minds |

## Tested

On 2026-12-17 with revision `956bc8e`, on a Mac with Podman. All commands of steps 1 to 9 ran in
order on a new demo server, with the expected results. They ran as one script, not in a terminal,
so nobody has seen the question of `import` in step 9 there. The tests cover it.
