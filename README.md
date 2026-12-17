# Deploy Administration Guide

This directory contains sysadmin-oriented documentation for `deploy`.

**New to servers? Read the [Safety Guide](./docs/07-safety-guide.md) first.** It is one page.

Recommended reading order:

1. [Installation And Bootstrap](./docs/01-installation-and-bootstrap.md)
2. [Testing And Safe Generation](./docs/02-testing-and-safe-generation.md)
3. [Site Lifecycle](./docs/03-site-lifecycle.md)
4. [Site Types](./docs/04-site-types.md)
5. [Adopting Legacy Sites](./docs/05-adopting-legacy-sites.md)
6. [Upgrading From 1.0.5 Or Earlier](./docs/06-upgrading-from-1.0.5.md)
7. [Safety Guide](./docs/07-safety-guide.md)

## Upgrading

**If a server runs version 1.0.5 or earlier, follow
[Upgrading From 1.0.5 Or Earlier](./docs/06-upgrading-from-1.0.5.md) now.** These versions
have serious security holes, and installing the new version alone does not close them.
`deploy version` prints the installed version.

The [changelog](./CHANGELOG.md) lists what each version changes.

## Overview

The current deploy model supports these site types:

- `static`
- `wsgi`
- `redirect`
- `proxy`
- `custom`
- `go`

The main commands are:

- `deploy show`
- `deploy export`
- `deploy import`
- `deploy create`
- `deploy adopt`
- `deploy restart`
- `deploy start`
- `deploy stop`
- `deploy update`
- `deploy logs`
- `deploy delete`
- `deploy bootstrap-apache`
- `deploy version`

Typical workflow:

1. Install the tool with `uv tool install .`
2. Bootstrap Apache shared config
3. Use `--dry-run` and `--configtest` before touching live config
4. Create or adopt site records
5. Operate sites with `show`, `restart`, `update`, `logs`, and `delete`

