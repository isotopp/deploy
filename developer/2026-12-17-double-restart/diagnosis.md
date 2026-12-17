# Why deploy pauses between its two Apache restarts

> **Solved in version 2.0.0.** `deploy` now waits for the certificate, as recommended below. The
> [report of T-25](../2026-12-17-security-review/reports/T-25.md) says how. This text describes the
> version before. The laboratory in `reproduce/` is gone, because it replaced parts of the old code.
> It is in the Git history: `git show d71e4f3:developer/2026-12-17-double-restart/reproduce/lab.py`.
> Its authority is now in [tests/linux/authority.py](../../tests/linux/authority.py), and its cases
> are in [test_certificates.py](../../tests/linux/test_certificates.py).
>
> One statement below is wrong: a restart does *not* reset the time that mod_md waits after an
> error. It only removes the files that mention it. A second restart or a reload then resets it.

## The answer

mod_md gets certificates in the background, after Apache has started. The first restart only
starts this work. The finished certificate waits in a staging directory, and Apache loads it at
its next start or reload. If the second restart comes before the certificate is finished, there
is nothing to load. Apache then keeps the old certificate, which does not contain the new name,
until something restarts or reloads it again. The pause of five seconds is a guess at how long
the certificate takes.

Going too fast can also fail in two rarer and worse ways:

- **systemd refuses to start Apache.** It allows five starts in ten seconds, and every `deploy`
  command uses two. Without the pause, the third command in a row left Apache stopped.
- **The renewal gets stuck.** This happens if Apache stops while the CA's answer to the new order
  is on its way. mod_md forgets the order, the CA does not, and it refuses every later one.

It is not known which of the three the operator saw. The first is by far the most likely,
because it happens every time.

## The five questions

**1. What fails, and who sees what?** Visitors of the new site get a certificate warning, because
the certificate lacks its name. Other sites keep working. On a server that has no certificate yet,
all its sites answer 503 with a certificate from "Apache Managed Domain Fallback". The operator
sees nothing: `deploy` reports success. The error log only has the notice `AH10059 ... will be
activated on next (graceful) server restart`, a little later.

mod_md finishes the certificate by itself, but never activates it by itself. The next `deploy`
command that restarts Apache does, or the reload after Fedora's log rotation. One reload was
enough in all 60 runs of the main measurement that had failed.

**2. Are five seconds enough?** Only sometimes. These decide it:

- How long the CA needs to issue, and whether it tells clients to wait. The source of Let's
  Encrypt's server asks for three seconds if a certificate is not ready at once.
- The version of mod_md. Apache 2.4.72 is the first that obeys this request. So the same CA now
  takes about seven seconds where it took under five without the request. **Five seconds may have
  worked for years and stop working with this update.**
- The number of names. mod_md asks for every name twice, one after the other, and `deploy` puts
  all names into one certificate.
- The time per request, and the creation of a 4096-bit RSA key, which varies.

**3. Does the kill matter?** Not for this problem. A plain restart and a graceful reload fail at the
same pauses. After a kill, mod_md continued the same order. There was no stale lock and no broken
file, and the port was free. The stuck renewal also happens with all three methods.

**4. Who needs the second restart?** Only a command that adds a name which the certificate lacks.
A removed site does not: mod_md orders nothing, because the old certificate still covers the rest.
The removed name stays in the certificate until the normal renewal. `restart`, and `update` of an
existing site, do not need it either, unless an earlier certificate still waits.

**5. What would be robust?** Wait for the certificate, then reload once. See below.

## Measurements

All times are in seconds. The CA answered each request after 0.1 seconds. "Works" means that
Apache served a new certificate with the new name half a second after the last restart.

New site, the real `restart_httpd` with another pause, five runs for each cell:

| The CA issues after | pause 0 | 1 | 2 | 5 | 10 | certificate ready, with pause 10 |
|---|---|---|---|---|---|---|
| at once | 0/5 | 0/5 | 0/5 | 5/5 | 5/5 | 2.5 to 4.5 |
| 2, client told to wait 3 | 0/5 | 0/5 | 0/5 | **0/5** | 5/5 | 5.6 to 6.1 |
| 8, client told to wait 3 | 0/5 | 0/5 | 0/5 | **0/5** | 0/5 | 12.0 to 14.6 |
| 2, client not told to wait | | | | 3/3 | 3/3 | 4.6 to 4.9 |

There is no chance in it: no cell is mixed. In every failed run Apache served the old serial number
from the test CA, with two names instead of three, and status 200 for a client that ignores the
warning. `job.json` in the staging directory said `finished: false` or did not exist yet. An early
second restart also delays the certificate, mostly by up to two seconds and once by six.

Other ways to restart, where the CA issues after 2 seconds, three runs for each cell:

| Method | pause 0 | 2 | 5 | 10 |
|---|---|---|---|---|
| restart, restart | 0/3 | 0/3 | 0/3 | 3/3 |
| reload, reload | 0/3 | 0/3 | 0/3 | 3/3 |
| kill and restart, reload | 0/3 | 0/3 | 0/3 | 3/3 |

One more name on a server that already has sites, where the CA issues after 2 seconds, two runs each:

| Sites before | 1 | 5 | 15 | 30 |
|---|---|---|---|---|
| Certificate ready after | 5.8, 5.8 | 6.7, 7.6 | 10.2, 9.8 | 14.3, 14.3 |

Other cases:

| Case | Result |
|---|---|
| Removed site; same names again | 0 orders in 8 of 8 runs, same certificate, with one restart and with two |
| `restart_httpd` six times in a row, pause 0 or 0.5 | the third call fails, "Start request repeated too quickly", Apache stays down (2 of 2 each) |
| The same with pause 5 | all six calls work (2 of 2) |
| Apache stopped while the answer to the order is on its way | stuck in 9 of 9 runs: 3 kills, 3 restarts, 3 reloads. Another restart did not help |
| The same by chance, pauses from 0 to 0.8 in steps of 0.1 | stuck at 0.8 only (one run each) |
| Two new sites in a row, pause 5, slow CA (8) | the second site has no certificate even after one more reload (4 of 4). mod_md first finishes the order for the first site |
| Apache down while the CA checks the new name | mod_md made a new order after the start and succeeded (one run) |
| First certificate of a server, slow CA | fallback certificate and 503 until a reload (one run) |

In the stuck case the log repeats `alreadyReplaced` with `AH10056`, at growing intervals.
`MDRenewViaARI off` and a restart solved it in 8 of 9 runs within 45 seconds. In the ninth, mod_md
still used its old staging data. It deletes that data at a restart after a recorded error.

## Other suspects

- **First-run delay:** none. mod_md starts at once (`MDInitialDelay` is 0).
- **Retry back-off:** 30 seconds, doubling, plus or minus half. It only matters after an error.
  A restart does not reset it, see the note at the top.
- **Changed `MDomain`:** correct, but harmless. mod_md sees that the certificate "does not cover all
  domains" and orders a new one. It keeps the old one until then.
- **OCSP stapling:** off by default, and `deploy` does not turn it on.
- **RestartSec:** not used, because the unit has no automatic restart.
- **Leftover semaphores after the kills:** none.

## How certain this is

Proven by experiment: the main cause, its timing, the healing by a reload, the removed site, the
start limit, and that the kill does not matter.

Proven only against an imitation: the stuck renewal, and the wait of three seconds. Pebble does
neither by itself. The proxy in the test does, after the current source of Let's Encrypt's server
(Boulder: `sa/saro.go`, `wfe2/wfe.go`). Whether production is configured so is likely, not proven.
By that source, the block ends when the forgotten order fails or expires.

Only likely: that older versions of mod_md were quicker for lack of the three seconds. Their source
was not tested, only the same version without the request.

Not tested: the real Let's Encrypt, its real delays, other versions of Apache, WSGI sites, WebSocket
connections, and a real server under load.

Versions: Fedora 45 (aarch64), httpd and mod_md 2.4.72-3 (mod_md calls itself 2.6.10),
systemd 262.2, Pebble 2.10.0, Podman 6.2.1.

## Recommendation for a later version

1. Compare the names in `ssldomain.conf` with the active certificate. If it covers them all,
   restart Apache once and stop there.
2. Otherwise restart once, then wait until the staged certificate covers all names. Look every
   half second, for up to 90 seconds. Stop early if `job.json` counts an error.
3. Then reload once (`systemctl reload httpd.service`), connect to the new site, and check its
   certificate.
4. If the limit passes, do not fail, and do not restart. Say for example:

   > The site is set up, but its certificate is not ready yet. Apache continues to ask for it.
   > Until then, browsers show a warning. Look for AH10059 in /var/log/httpd/error.log, then run:
   > systemctl reload httpd.service

Which signal to wait for:

| Signal | For | Against |
|---|---|---|
| Files in `/var/lib/httpd/md/staging/<first name>` | Needs no configuration. `pubcert.pem` shows the names, `job.json` shows `finished` and errors. Both were right in every run | Internal format, could change. Needs root |
| The `md-status` handler | Documented, same content, agreed with the files | Needs a new protected address in Apache |
| `MDMessageCmd` (`renewed`, `installed`) | Documented. Came for each of three sites in a row | Only one command can be set, and the operator may have one. `renewed` runs as `apache`. If it fails, mod_md counts an error |

The files are the best choice. Check the names and not only `finished`, because a finished
certificate may belong to the previous change.

Why a reload: it activated the certificate every time. It does not cut connections, so it needs no
kill: an open download survived, and did not delay the new certificate. It starts no unit, so it
should not count towards the start limit.

Risks: `deploy` would take longer when the CA is slow. An old Apache process lives until its last
connection ends. A shorter or missing pause makes the start limit matter, so do not simply remove
it. Restarting while mod_md works should be avoided, because of the stuck renewal.

Test on a real server: the real duration with many names, a reload with WSGI sites and WebSocket
connections, and the message with an unreachable CA.

Also worth a fix: `restart_httpd` fails if Apache is not running, because `systemctl kill` then
fails first. So after the start limit, no `deploy` command brings Apache back. The operator needs
`systemctl reset-failed httpd.service` and `systemctl start httpd.service`.

## What the operator can check

These commands only read. Run them as root, and replace `NAME` with a site.

```sh
rpm -q httpd mod_md
# When certificates were ready, stuck or refused. Compare with the times of the restarts.
grep -hE 'AH10059|AH10056|AH10064|alreadyReplaced' /var/log/httpd/error.log*
grep -hE 'resuming normal operations' /var/log/httpd/error.log*
# Was Apache refused a start?
journalctl -u httpd.service --no-pager | grep -E 'too quickly|Started|Failed'
# Is a certificate waiting, and how did the last renewal go ("starting" to "finished")?
ls -lR /var/lib/httpd/md/staging
cat /var/lib/httpd/md/domains/*/job.json
# Which certificate do visitors get?
openssl s_client -connect localhost:443 -servername NAME </dev/null 2>/dev/null |
    openssl x509 -noout -serial -issuer -dates -ext subjectAltName
```

The time between "starting" and "finished" in `job.json` is the real answer to question 2.

## Run it again

The measurements need the old code and the old laboratory, see the note at the top. The tests of the
new code run with

```sh
tests/linux/run.sh tests/linux/test_certificates.py
```

The last two cases in the table of other cases, and the run by chance, came from experiments that
are not kept.
