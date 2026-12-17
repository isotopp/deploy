from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .apache import render_ssldomain_config, site_hostnames_from_dir
from .errors import ProjectValidationError, SettingsError
from .fs import FileSystem, read_text
from .runner import CommandRunner
from .runtime import ExecutionContext
from .settings import DeploySettings, load_stored_settings
from .status_page import (
    check_additional_addresses,
    defines_status_page,
    fetch_external_ip,
    old_status_warnings,
    render_status_addresses,
    replace_status_addresses,
)
from .validation import check_email

COMBINEDIO_LOG_FORMAT = '      LogFormat "%h %l %u %t \\"%r\\" %>s %b \\"%{{Referer}}i\\" \\"%{{User-Agent}}i\\" %I %O" combinedio'  # noqa: E501

HTTPD_CONF_TEMPLATE = """ServerRoot "/etc/httpd"
ServerTokens Prod

Listen 80
# Liste 443 in ssl.conf elsewhere

Include conf.modules.d/*.conf

User apache
Group apache

ServerAdmin {server_admin}

<Directory />
    AllowOverride none
    Require all denied
</Directory>

DocumentRoot "/var/www/html"

<Directory "/var/www">
    AllowOverride None
    # Allow open access:
    Require all granted
</Directory>

<Directory "/var/www/html">
    Options SymLinksIfOwnerMatch
    AllowOverride None
    Require all granted
</Directory>

<IfModule dir_module>
    DirectoryIndex index.html
</IfModule>

<Files ".ht*">
    Require all denied
</Files>

ErrorLog "/var/log/httpd/error.log"
LogLevel warn

<IfModule log_config_module>
    LogFormat "%h %l %u %t \\"%r\\" %>s %b \\"%{{Referer}}i\\" \\"%{{User-Agent}}i\\"" combined
    LogFormat "%h %l %u %t \\"%r\\" %>s %b" common

    <IfModule logio_module>
__COMBINEDIO_LOG_FORMAT__
    </IfModule>

    CustomLog "/var/log/httpd/access.log" combined
</IfModule>

<Directory "/var/www/cgi-bin">
    AllowOverride None
    Options None
    Require all granted
</Directory>

<IfModule mime_module>
    TypesConfig /etc/mime.types
    AddType application/x-compress .Z
    AddType application/x-gzip .gz .tgz
    AddType text/html .shtml
    AddOutputFilter INCLUDES .shtml
</IfModule>

AddDefaultCharset UTF-8

<IfModule mime_magic_module>
    MIMEMagicFile conf/magic
</IfModule>

{status_addresses}
EnableSendfile on

IncludeOptional conf.d/*.conf
IncludeOptional conf.sites.d/*.conf
"""

SSL_CONF_CONTENT = """Listen 443 https

SSLPassPhraseDialog exec:/usr/libexec/httpd-ssl-pass-dialog

SSLSessionCache         shmcb:/run/httpd/sslcache(512000)
SSLSessionCacheTimeout  300

SSLCryptoDevice builtin


<VirtualHost _default_:443>
\t#ErrorLog logs/ssl_error_log
\t#TransferLog logs/ssl_access_log
\t#LogLevel warn
\t
\tSSLEngine on
\tSSLHonorCipherOrder on
\t
\tSSLCipherSuite PROFILE=SYSTEM
\tSSLProxyCipherSuite PROFILE=SYSTEM
\t#SSLCertificateFile /etc/pki/tls/certs/localhost.crt
\t#SSLCertificateKeyFile /etc/pki/tls/private/localhost.key
\t
\t#<FilesMatch "\\.(cgi|shtml|phtml|php)$">
\t#    SSLOptions +StdEnvVars
\t#</FilesMatch>
\t#<Directory "/var/www/cgi-bin">
\t#    SSLOptions +StdEnvVars
\t#</Directory>
\t#
\tBrowserMatch "MSIE [2-5]" \\
\t         nokeepalive ssl-unclean-shutdown \\
\t         downgrade-1.0 force-response-1.0
\t
\t#CustomLog logs/ssl_request_log \\
\t#          "%t %h %{SSL_PROTOCOL}x %{SSL_CIPHER}x \\"%r\\" %b"
\t
</VirtualHost>
"""

BROTLI_CONF_CONTENT = """# LoadModule brotli_module modules/mod_brotli.so
# 
"""

DAV_CONF_CONTENT = """# LoadModule dav_module modules/mod_dav.so
# LoadModule dav_fs_module modules/mod_dav_fs.so
# LoadModule dav_lock_module modules/mod_dav_lock.so
# 
"""

CGI_CONF_CONTENT = """# This configuration file loads a CGI module appropriate to the MPM
# which has been configured in 00-mpm.conf.  mod_cgid should be used
# with a threaded MPM; mod_cgi with the prefork MPM.
# 
# <IfModule !mpm_prefork_module>
#    LoadModule cgid_module modules/mod_cgid.so
# </IfModule>
# <IfModule mpm_prefork_module>
#    LoadModule cgi_module modules/mod_cgi.so
# </IfModule>
# 
# 
"""

HTTPD_LOGROTATE_CONTENT = """# Note that logs are not compressed unless "compress" is configured,
# which can be done either here or globally in /etc/logrotate.conf.
/var/log/httpd/*.log {
    compress
    create 0644 root root
    daily
    dateext
    delaycompress
    missingok
    createolddir 0700 root root
    olddir /var/log/httpd/OLD
    rotate 30
    sharedscripts
    postrotate
        /bin/systemctl reload httpd.service > /dev/null 2>/dev/null || true
    endscript
}
"""


def proxy_macro(
    signature: str,
    upstream: str,
    *,
    tls: str = "",
    preserve_host: bool = True,
    refusal: str = "",
) -> str:
    return f"""<Macro {signature}>
    <VirtualHost *:80>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        RewriteEngine On
        RewriteRule ^(.*)$ https://%{{HTTP_HOST}}$1 [R=301,L]
    </VirtualHost>

    <VirtualHost *:443>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        SSLEngine on
{tls}        ProxyPreserveHost {"On" if preserve_host else "Off"}

        ProxyPass "/" "{upstream}/" nocanon upgrade=websocket
        ProxyPassReverse "/" "{upstream}/"

        RequestHeader set X-Forwarded-Proto %{{REQUEST_SCHEME}}s
        RequestHeader set X-Forwarded-For %{{REMOTE_ADDR}}s
        RequestHeader set X-Real-IP %{{REMOTE_ADDR}}s
        AllowEncodedSlashes NoDecode
{refusal}
        Timeout 600
        ProxyTimeout 600
    </VirtualHost>
</Macro>"""


def proxy_macros_content() -> str:
    tls = (
        "        SSLProxyEngine on\n"
        "        SSLProxyVerify require\n"
        "        SSLProxyCheckPeerName on\n"
        '        SSLProxyCACertificateFile "$ca_file"\n'
    )
    # Go sites use this macro as well, and their site files define this name. A macro of
    # their own would stop Apache while macros.conf is from an older version of deploy.
    refusal = (
        "        <IfDefine refuse-dotfiles-$host>\n"
        "            Use RefuseHiddenAddresses\n"
        "        </IfDefine>\n"
    )
    return "\n\n".join(
        [
            proxy_macro(
                "ProxyVHost $host $toport", "http://127.0.0.1:$toport", refusal=refusal
            ),
            proxy_macro("ProxyHttpVHost $host $upstream", "http://$upstream"),
            # mod_proxy uses the backend name for TLS SNI when host preservation is off.
            proxy_macro(
                "ProxyHttpsVHost $host $upstream $ca_file",
                "https://$upstream",
                tls=tls,
                preserve_host=False,
            ),
        ]
    )


def macros_conf_content(admin_email: str) -> str:
    return MACROS_CONF_TEMPLATE.replace("__ADMIN_EMAIL__", admin_email)


MACROS_CONF_TEMPLATE = (
    """# The contact for this server's certificates. It comes from /etc/deploy/config.json.
# Change it with `deploy bootstrap-apache --admin-email`.
<IfModule md_module>
    MDContactEmail __ADMIN_EMAIL__
</IfModule>

# Show Apache's status page to the operator, at https://localhost/server-status, and not
# under the name of a site. A site's name is never an IP address, so the addresses of
# this server work too. Requests that another web server passes on come from this server,
# but not from the operator. They normally have one of the headers below.
#
# The first line of each section undoes what older versions of deploy wrote into httpd.conf,
# for all sites. So a site's own page or application gets these addresses.
<IfDefine !server-status-addresses>
    Define server-status-addresses "127.0.0.1 ::1"
</IfDefine>
<Location "/server-status">
    SetHandler none
    <IfModule status_module>
        <If "%{HTTP_HOST} =~ m#^(?:localhost|[0-9.]+|\\[[0-9a-f:.]+\\])(?::[0-9]*)?$#i \\
            && -z req_novary('X-Forwarded-For') && -z req_novary('Forwarded') \\
            && -z req_novary('X-Real-IP') && -z req_novary('Via')">
            SetHandler server-status
            Require ip ${server-status-addresses}
        </If>
    </IfModule>
</Location>
<Location "/server-info">
    SetHandler none
</Location>

# Refuse hidden files, and everything in hidden directories, on the whole server. This
# includes sites that were written by hand. What an application or another server
# answers is not a file, so it is not affected.
#
# Apache applies <If> sections last. So no Directory, Files or Location section and no
# .htaccess file can publish a hidden file by accident. A site can allow one with an <If>
# section of its own, see docs/04-site-types.md.
#
# The conditions: the path of the file has a hidden part,
# and that part is not just in the path of the document root, or its .well-known,
# and it is not a visible name in a .well-known directory that an Alias puts at the top.
<If "%{REQUEST_FILENAME} =~ m#(?s)^/(?:.*/)?\\.# \\
    && '%{DOCUMENT_ROOT}|%{REQUEST_FILENAME}' \\
        !~ m#(?s)^([^|]*?)/*\\|\\1(?=/|$)(?:/\\.well-known(?=/|$))?(?!.*/\\.)# \\
    && (%{REQUEST_URI} !~ m#(?s)^/\\.well-known/(?!(?:.*/)?\\.)# \\
        || %{REQUEST_FILENAME} =~ m#/\\.(?!well-known(?:/|$))#)">
    Require all denied
    <IfModule access_compat_module>
        # Otherwise `Satisfy Any` in rules for Apache 2.2 would undo the line above.
        Satisfy All
    </IfModule>
</If>

# Refuse addresses with a hidden part before an application sees them. It may serve files
# from its checkout. %2f is a slash that Apache leaves for the application to decode.
<Macro RefuseHiddenAddresses>
    <LocationMatch "(?!^)(?:/|%2[fF])\\.|^/\\.(?!well-known(?:/|$))">
        Require all denied
    </LocationMatch>
    # Apache resolves ".." before it decodes %2f, and applications often after. So both
    # could see different names in an address with both. Browsers do not send such addresses.
    <If "%{THE_REQUEST} =~ m#^[^?]*%2f#i \\
        && %{THE_REQUEST} =~ m#^[^?]*(?:/|%2f)(?:\\.|%2e){2}(?:/|%2f|[? ])#i">
        Require all denied
    </If>
</Macro>

# Publish the files below $docroot, except hidden ones. Document roots are often
# Git checkouts, which contain .git and may contain .env.
# Apache applies Location sections after all Directory and Files sections, so no
# grant for a directory can undo the denial. It sees the decoded address.
<Macro ServeFiles $docroot>
    <Directory $docroot>
        Options SymLinksIfOwnerMatch
        AllowOverride None
        Require all granted
    </Directory>
    # A hidden name below the top level, or at the top level unless it is .well-known.
    <LocationMatch "(?!^)/\\.|^/\\.(?!well-known(?:/|$))">
        Require all denied
    </LocationMatch>
</Macro>

# A site can replace its document root, or a directory above it, with a link. ServeFiles only
# checks the links below the document root. So the site file names the first directory that
# the site can change. Links above it are from root and may lead to files of another user.
<Macro CheckLinks $host>
    <IfDefine check-links-$host>
        <Directory ${check-links-$host}>
            Options SymLinksIfOwnerMatch
        </Directory>
    </IfDefine>
</Macro>

# Let visitors list the directories below $docroot that have no index.html.
# Use it after ServeFiles, whose Options it extends. Apache leaves out names that it
# refuses to serve, so hidden files and links to other owners' files are not listed.
<Macro ListFiles $docroot>
    <IfModule autoindex_module>
        <Directory $docroot>
            Options +Indexes
            # These replace the server's options, which could show refused names.
            IndexOptions FancyIndexing HTMLTable VersionSort NameWidth=* Charset=UTF-8
            # This also leaves out .well-known, which is served.
            IndexIgnore .??*
        </Directory>
        # Fedora's welcome.conf turns listings off for the top directory.
        <LocationMatch "^/+$">
            Options +Indexes
        </LocationMatch>
        <LocationMatch "^/\\.well-known(?:/|$)">
            Options -Indexes
        </LocationMatch>
    </IfModule>
</Macro>

<Macro VHost $host>
    <VirtualHost *:80>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        DocumentRoot /var/www/$host
        Use ServeFiles /var/www/$host
        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        RewriteEngine On
        RewriteRule ^(.*)$ https://%{HTTP_HOST}$1 [R=301,L]
    </VirtualHost>

    <VirtualHost *:443>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        DocumentRoot /var/www/$host
        Use ServeFiles /var/www/$host

        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        SSLEngine On
    </VirtualHost>
</Macro>

<Macro StaticVHost $host $docroot>
    <VirtualHost *:80>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        DocumentRoot $docroot
        Use CheckLinks $host
        Use ServeFiles $docroot
        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        RewriteEngine On
        RewriteRule ^(.*)$ https://%{HTTP_HOST}$1 [R=301,L]
    </VirtualHost>

    <VirtualHost *:443>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        DocumentRoot $docroot
        Use CheckLinks $host
        Use ServeFiles $docroot
        # The site file defines this name if the operator allows listings.
        <IfDefine listing-$host>
            Use ListFiles $docroot
        </IfDefine>

        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        SSLEngine On
    </VirtualHost>
</Macro>

"""
    + proxy_macros_content()
    + """

<Macro PyApp $host $title $appdir $unixuser $unixgroup>
    <VirtualHost *:80>
        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        DocumentRoot /var/www/$host
        Use ServeFiles /var/www/$host
        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        RewriteEngine On
        RewriteRule ^(.*)$ https://%{HTTP_HOST}$1 [R=301,L]
    </VirtualHost>

    <VirtualHost *:443>
        ProxyPreserveHost On

        ServerName $host
        ServerAdmin __ADMIN_EMAIL__

        # The application answers everything outside /static, so no file needs a
        # document root. This one only applies if the WSGI setup is broken, and must
        # not be $appdir, where the source code is.
        DocumentRoot /var/www/$host
        <Directory /var/www/$host>
            Require all denied
        </Directory>

        Use CheckLinks $host
        Alias /static $appdir/$title/static
        <Directory $appdir/$title/static>
            Require all granted
        </Directory>
        # Apache serves these files itself, so the site's option does not open them.
        <LocationMatch "(?s)^/static(?=/).*/\\.">
            Require all denied
        </LocationMatch>
        # The site file defines this name if the operator lets the application answer them.
        <IfDefine !allow-dotfiles-$host>
            Use RefuseHiddenAddresses
        </IfDefine>

        WSGIDaemonProcess $title processes=5 threads=2 user=$unixuser group=$unixgroup \\
            display-name=%{GROUP} maximum-requests=100 python-home=$appdir/venv \\
            python-path=$appdir/src
        WSGIProcessGroup $title
        WSGIScriptAlias / $appdir/app.wsgi
        <Directory $appdir>
            Options SymLinksIfOwnerMatch
            AllowOverride None
            Require all denied
            <Files app.wsgi>
                Require all granted
            </Files>
        </Directory>

        ErrorLog /var/log/httpd/error-$host.log
        CustomLog /var/log/httpd/access-$host.log combined

        SSLEngine On
    </VirtualHost>
</Macro>

<Macro RedirectVHost $fromdomain $todomain>
    <VirtualHost *:80>
        ServerName $fromdomain
        ServerAdmin __ADMIN_EMAIL__
        ErrorLog /var/log/httpd/error-$fromdomain.log
        CustomLog /var/log/httpd/access-$fromdomain.log combined
        RewriteEngine On
        RewriteCond %{HTTP_HOST} ^$fromdomain$ [NC]
        RewriteRule ^/(.*)$ http://$todomain/$1 [R=301,L]
    </VirtualHost>

    <VirtualHost *:443>
        ServerName $fromdomain
        ServerAdmin __ADMIN_EMAIL__
        ErrorLog /var/log/httpd/error-$fromdomain.log
        CustomLog /var/log/httpd/access-$fromdomain.log combined
        SSLEngine On
        RewriteEngine On
        RewriteCond %{HTTP_HOST} ^$fromdomain$ [NC]
        RewriteRule ^/(.*)$ https://$todomain/$1 [R=301,L]
    </VirtualHost>
</Macro>
"""
)


def ensure_include(text: str, include_line: str) -> str:
    if include_line in text:
        return text
    text = text.rstrip() + "\n"
    return f"{text}{include_line}\n"


def existing_ssldomain_hostnames(path: Path, fqdn: str) -> list[str]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.startswith("MDomain "):
            continue
        hostnames = line.removeprefix("MDomain ").split()
        return [hostname for hostname in hostnames if hostname != fqdn]
    return []

def merge_hostnames(required: list[str], existing: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for hostname in [*required, *existing]:
        if hostname not in seen:
            seen.add(hostname)
            merged.append(hostname)
    return merged


@dataclass(frozen=True)
class BootstrapResult:
    written: dict[str, Path]
    admin_email: str
    external_ip: str | None = None
    additional_ips: tuple[str, ...] = ()
    # No earlier run stored an address, so the operator has not seen the terms.
    first_run: bool = False
    warnings: tuple[str, ...] = ()


def stored_admin_email(record: dict[str, object], path: Path) -> str:
    value = record.get("admin_email")
    if value is None:
        raise SettingsError(
            "deploy does not know your email address yet. Apache and Let's Encrypt need the "
            "address of the person who runs this server. Run this command once with it: "
            "deploy bootstrap-apache --admin-email <your address>"
        )
    try:
        check_email("admin_email", value)
    except ProjectValidationError as exc:
        raise SettingsError(
            f"{path}: {exc}. Run this command once with "
            "deploy bootstrap-apache --admin-email <your address>"
        ) from exc
    return str(value)


def other_server_admin_warnings(httpd_conf: Path, admin_email: str) -> list[str]:
    """Report addresses that an earlier `bootstrap-apache --all` may have left behind.

    Only `--all` replaces httpd.conf, because operators edit it by hand. The address itself
    is not repeated: it may belong to somebody else.
    """
    warnings = []
    text = httpd_conf.read_text(encoding="utf-8", errors="replace")
    for number, line in enumerate(text.splitlines(), start=1):
        match = re.fullmatch(r"\s*ServerAdmin\s+(.*?)\s*", line, re.IGNORECASE)
        address = match[1].strip("\"'") if match else ""
        # Fedora's default, root@localhost, is harmless.
        if re.search(r"@[^@]*\.", address) and address.lower() != admin_email.lower():
            warnings.append(
                f"line {number} of {httpd_conf} names another address, perhaps from an earlier "
                f"version of deploy. If it is not yours, change the line to "
                f"'ServerAdmin {admin_email}', run 'apachectl configtest', and restart Apache"
            )
    return warnings


def bootstrap_added_files(
    settings: DeploySettings, fs: FileSystem, admin_email: str, status_addresses: list[str]
) -> dict[str, Path]:
    paths = settings.paths
    httpd_text = read_text(paths.httpd_conf)
    if status_addresses:
        httpd_text = replace_status_addresses(httpd_text, status_addresses, paths.httpd_conf)
    reporter = fs.context.reporter
    with reporter.step("ensure apache site directory") if reporter else _noop_context():
        fs.mkdir(paths.apache_sites_dir)
    with reporter.step("discover existing site hostnames") if reporter else _noop_context():
        existing_hostnames = site_hostnames_from_dir(paths.apache_sites_dir)
    with reporter.step("write bootstrap added files") if reporter else _noop_context():
        written = {
            "macros_conf": fs.replace_text(
                paths.apache_macros_config, macros_conf_content(admin_email)
            ),
            "ssldomain_conf": fs.replace_text(
                paths.apache_tls_config,
                render_ssldomain_config(existing_hostnames, fqdn=paths.machine_fqdn),
            ),
        }
        written["httpd_conf"] = fs.replace_text(
            paths.httpd_conf,
            ensure_include(httpd_text, paths.apache_sites_include),
        )
    return written


def bootstrap_ip_only(
    settings: DeploySettings,
    fs: FileSystem,
    status_addresses: list[str],
) -> dict[str, Path]:
    reporter = fs.context.reporter
    with reporter.step("update status ip restrictions") if reporter else _noop_context():
        path = settings.paths.httpd_conf
        updated = replace_status_addresses(read_text(path), status_addresses, path)
        return {"httpd_conf": fs.replace_text(path, updated)}


def render_httpd_conf(status_addresses: list[str], admin_email: str) -> str:
    return HTTPD_CONF_TEMPLATE.replace(
        "__COMBINEDIO_LOG_FORMAT__",
        COMBINEDIO_LOG_FORMAT,
    ).format(
        server_admin=admin_email,
        status_addresses=render_status_addresses(status_addresses),
    )


def bootstrap_all(
    settings: DeploySettings,
    fs: FileSystem,
    runner: CommandRunner,
    status_addresses: list[str],
    admin_email: str,
) -> dict[str, Path]:
    paths = settings.paths
    httpd_root = paths.httpd_conf.parent.parent
    new_backup = _new_backup(settings)

    reporter = fs.context.reporter
    # The tree itself stays in place, and the backup of an earlier run too, until Apache has
    # accepted the new files.
    with reporter.step("copy apache tree") if reporter else _noop_context():
        runner.run(["rm", "-rf", str(new_backup)])
        runner.run(["cp", "-a", str(httpd_root), str(new_backup)])

    with reporter.step("ensure apache site directory") if reporter else _noop_context():
        fs.mkdir(paths.apache_sites_dir)
    with reporter.step("discover existing site hostnames") if reporter else _noop_context():
        existing_hostnames = site_hostnames_from_dir(httpd_root / "conf.sites.d")
    with reporter.step("write bootstrap all files") if reporter else _noop_context():
        written: dict[str, Path] = {}
        written["httpd_conf"] = fs.replace_text(
            paths.httpd_conf,
            render_httpd_conf(status_addresses, admin_email),
        )
        written["ssl_conf"] = fs.replace_text(paths.ssl_conf, SSL_CONF_CONTENT)
        written["brotli_module_conf"] = fs.replace_text(
            paths.brotli_module_conf, BROTLI_CONF_CONTENT
        )
        written["dav_module_conf"] = fs.replace_text(paths.dav_module_conf, DAV_CONF_CONTENT)
        written["cgi_module_conf"] = fs.replace_text(paths.cgi_module_conf, CGI_CONF_CONTENT)
        written["httpd_logrotate"] = fs.replace_text(paths.httpd_logrotate, HTTPD_LOGROTATE_CONTENT)
        written["macros_conf"] = fs.replace_text(
            paths.apache_macros_config, macros_conf_content(admin_email)
        )
        written["ssldomain_conf"] = fs.replace_text(
            paths.apache_tls_config,
            render_ssldomain_config(existing_hostnames, fqdn=paths.machine_fqdn),
        )
    return written


def _new_backup(settings: DeploySettings) -> Path:
    return settings.paths.httpd_conf.parent.parent.with_name("httpd.bak.new")


def _keep_backup(settings: DeploySettings, runner: CommandRunner) -> None:
    httpd_root = settings.paths.httpd_conf.parent.parent
    httpd_backup = httpd_root.with_name("httpd.bak")
    runner.run(["rm", "-rf", str(httpd_backup)])
    runner.run(["mv", str(_new_backup(settings)), str(httpd_backup)])


def run_bootstrap(
    *,
    settings: DeploySettings,
    context: ExecutionContext,
    mode_all: bool,
    mode_ip_only: bool,
    admin_email: str | None = None,
    look_up_ip: bool = False,
    additional_ips: list[str] | None = None,
    check: Callable[[], object] = lambda: None,
) -> BootstrapResult:
    """Write the shared Apache configuration in the operator's name.

    `check` asks Apache whether it accepts the written files, and raises an error if not.

    Without `admin_email`, the address of an earlier run is used. The server's external
    address may see the status page with `mode_ip_only`, or with `look_up_ip` in other modes.
    """
    settings_file = settings.paths.deploy_config
    stored = load_stored_settings(settings_file)
    if admin_email is None:
        email = stored_admin_email(stored, settings_file)
    else:
        check_email("--admin-email", admin_email)
        email = admin_email
    fs = FileSystem(context)
    runner = CommandRunner(context)
    extra_ips = check_additional_addresses(additional_ips or [])
    external_ip = fetch_external_ip() if mode_ip_only or look_up_ip else None
    status_addresses = [*([external_ip] if external_ip else []), *extra_ips]

    if mode_all:
        try:
            written = bootstrap_all(settings, fs, runner, status_addresses, email)
            check()
        except BaseException:
            runner.run(["rm", "-rf", str(_new_backup(settings))], check=False)
            raise
        _keep_backup(settings, runner)
    else:
        if mode_ip_only:
            written = bootstrap_ip_only(settings, fs, status_addresses)
        else:
            written = bootstrap_added_files(settings, fs, email, status_addresses)
        check()

    warnings = []
    if not mode_all:
        warnings += other_server_admin_warnings(settings.paths.httpd_conf, email)
        if not status_addresses:
            httpd_conf = settings.paths.httpd_conf
            text = httpd_conf.read_text(encoding="utf-8", errors="replace")
            warnings += old_status_warnings(text, httpd_conf)
    if mode_ip_only and not defines_status_page(settings.paths.apache_macros_config):
        warnings.append(
            "the shared configuration is from an earlier version of deploy, so nobody can see "
            "the status page yet. Run `deploy bootstrap-apache` as well"
        )
    if mode_ip_only and admin_email is not None:
        warnings.append(
            "--ip does not change the address that Apache uses. "
            "Run `deploy bootstrap-apache` to apply it"
        )
    if admin_email is not None:
        # Last, so that a run that fails has to be repeated with the address.
        content = json.dumps({**stored, "admin_email": email}, indent=2, sort_keys=True) + "\n"
        written["settings_file"] = fs.replace_text(settings_file, content)

    return BootstrapResult(
        written=written,
        admin_email=email,
        external_ip=external_ip,
        additional_ips=tuple(extra_ips),
        first_run=stored.get("admin_email") is None,
        warnings=tuple(warnings),
    )


class _noop_context:
    def __enter__(self):
        return None

    def __exit__(self, exc_type, exc, tb):
        return False
