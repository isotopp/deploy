# Safety Guide

Read this page before you put your first site online. It takes ten minutes.

A server on the internet is attacked every day, also yours. Nobody has chosen you: programs try
every address. These five rules keep most of them out.

## 1. Who Can Push Can Run Programs On Your Server

`deploy update` gets the newest commits and then runs what they contain: the application of a
`wsgi` or `go` site, its build, and the [updater](03-site-lifecycle.md#updater) of any site. So
everybody who can push to the repository can run programs on your server.

`deploy` runs them as the user of that site, not as root. This protects the other sites and the
server. It does not protect the site itself, its data and its passwords.

- Use only repositories that you own, or whose owner you trust like a friend with your house key.
- Read the new commits before you run `deploy update`, above all from other people.
- Give push access to few people. Remove them when they no longer work on it.
- Create one site for each application, so that each has its own user. Never put a site's user
  into the group `wheel`, and give it no rights in `sudo`.

## 2. Protect Your GitHub Account

Somebody with your GitHub account can push to all your repositories.

- Use a long password that you use nowhere else. A password manager remembers it for you.
- Turn on two-factor authentication in the settings of GitHub. Keep the recovery codes on paper.
- Look at the list of SSH keys and tokens in the settings now and then. Delete what you do not
  know or no longer need.

## 3. Use Deploy Keys, Not Tokens

A server needs a key to read a private repository. Use a **deploy key**: it can read one
repository and nothing else. A token or your own SSH key often opens all your repositories, so
never copy them to a server.

Leave "Allow write access" off. [Private Repositories](04-site-types.md#private-repositories)
shows every step.

## 4. Keep Secrets Out Of Git

Secrets are passwords, tokens, private keys, and files such as `.env`.

- **Never commit a secret.** Git keeps old commits, so deleting the file later does not help.
  Write the names of such files into `.gitignore`.
- **Never put a secret into a `static` site.** Everything in its checkout is public, except hidden
  files.
- Put the secrets of an application into a file that only the site's user can read. Here for a
  site `wiki`:

```sh
sudo -u wiki touch /home/wiki/.env
sudo -u wiki chmod 600 /home/wiki/.env
sudo -u wiki nano /home/wiki/.env
```

## 5. Paste Nothing That You Do Not Understand

This is true for commands from a web page, from a chat, or from a computer program like an AI.
As root, one line can give your server away.

It is also true for **fragments**, the Apache lines of a `custom` site. They can run programs as
root. `deploy import` shows them and asks. If you do not understand a line, the answer is no. Most
sites need no fragment: `static`, `proxy` and `redirect` do the usual things.

## If A Secret Leaks

A secret leaks if it was in a public repository, on a web page, in a chat or on a screenshot, even
for a minute. Programs look for them all the time.

1. **Make a new secret** where the old one came from, for example at GitHub or in the database.
2. Put the new one into the site, and check that the site works.
3. **Switch the old one off.** Only this really helps. Deleting the file or the commit does not.
4. Look for what somebody did with it, such as unknown logins, commits or bills.

## If A Site Is Hacked

Signs are pages that you did not write, programs that you do not know, a very busy server, or
mail from your provider. Stay calm. Here the site is named `blog`, and its user too.

1. **Write down what you see**, with the time. Make screenshots.
2. **Take the site offline.** This saves everything in a
   [backup](03-site-lifecycle.md#backups) first, and then removes the user with its programs:

   ```sh
   deploy delete blog
   ```

   If programs of the site still run, the message shows the commands that end them. Then run
   `deploy delete blog` again. If it keeps the account, for example of an
   [adopted site](05-adopting-legacy-sites.md#delete-behavior-for-adopted-sites), the warning
   shows what to do.
3. **Replace every secret that the site knew**, as in the last section. Also remove its deploy key
   at GitHub.
4. **Find the way in.** Look at the last commits, at who can push, and at the
   [logs](03-site-lifecycle.md#logs). Update the application and its libraries. Otherwise the
   attacker comes back on the same day.
5. **Check the rest of the server.**
   [Check Whether Somebody Became Root](06-upgrading-from-1.0.5.md#step-7-check-whether-somebody-became-root)
   shows how. If somebody did, rebuild the server.
6. **Create the site again** from a repository that you have checked.
   [Restore A Site](03-site-lifecycle.md#restore-a-site) says how to get your data back, and what
   not to copy.
7. **Tell the people whose data was there.** If the site has accounts of other people, you may have
   to report it by law. Ask an adult, or somebody who knows the rules in your country.

Do not be ashamed to ask for help early. It happens to professionals too.

## Every Month

- Update the server and restart it: `dnf upgrade`, then `reboot`.
- Read what `deploy` prints at the login. A notice with `ACTION NEEDED` means that
  [a person must do something](03-site-lifecycle.md#the-notice).
- Copy your data to another computer. The backups of `deploy delete` are on the same disk as the
  sites, and it makes them only when you delete a site.
- Delete sites that nobody needs. A site that does not exist cannot be hacked.
