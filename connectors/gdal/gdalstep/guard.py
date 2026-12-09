# Téléchargement d'une source, par le service de sortie de l'engine (poad-egress, docs/egress.md de poad), et garde
# des adresses sur leur forme.
#
# GDAL ne fait JAMAIS de requête réseau lui-même : une source donnée par adresse est d'abord téléchargée ICI, dans le
# dossier de travail de l'étape, puis GDAL lit le fichier local. Le téléchargement passe par la sortie que poad donne
# à l'étape (HTTP_PROXY / HTTPS_PROXY, jeton de l'étape dans l'adresse du proxy ; CONNECT pour https) : c'est elle qui
# résout le nom, juge chaque adresse, épingle l'IP et journalise l'appel (poad logs egress step=<étape>) ; sur poad.io,
# une étape n'a pas d'autre accès à internet. Ici ne reste qu'une seconde barrière sur la forme de l'adresse (nom ou
# adresse interne, projet poad, identifiant), à chaque redirection ; chaque saut repasse par la sortie.
#
# Sans sortie (essais du connecteur seulement, POAD_GDAL_TEST_ALLOW_INTERNAL=1) : lecture directe, le nom résolu ici,
# chaque
# adresse jugée (réseau privé, boucle locale, lien local, CGNAT, multicast ; IPv6 : ::1, fc00::/7, fe80::/10,
# ::ffff:a.b.c.d et 64:ff9b::/96 jugés sur leur IPv4, 64:ff9b:1::/48 refusé ; noms sans point, localhost, *.internal,
# *.svc, l'hôte de l'engine, les projets poad hébergés), puis la connexion part vers l'adresse VÉRIFIÉE (pas de seconde
# résolution : pas de « rebinding » DNS) ; en https, SNI et certificat sur le nom d'origine. Chaque redirection repasse
# par la garde.

import http.client
import ipaddress
import os
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from .step import Failure, info

MAX_REDIRECTS = 5
READ_TIMEOUT = 120  # secondes sans recevoir un octet : abandon
CHUNK = 1 << 20
INTERNAL_NAMES = ("localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes", "kubernetes.default", "metadata.google.internal", "metadata")
# Projets poad hébergés (<id>.poad.io, <id>.poad.dev, db.poad.dev, leurs applications <id>.poad.app, l'ancien
# <id>.app.poad.io…) : une étape ne lit pas un autre projet par son adresse publique ; elle passe par l'API du projet
# (http-request et un credential).
POAD_DOMAINS = ("poad.io", "poad.app", "poad.dev")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
NAT64_ANY = ipaddress.ip_network("64:ff9b::/32")


def _internal_v4(a):
    x, y = a.packed[0], a.packed[1]
    return (
        x == 0 or x == 10 or x == 127 or (x == 100 and 64 <= y <= 127) or (x == 169 and y == 254) or (x == 172 and 16 <= y <= 31)
        or (x == 192 and y == 168) or (x == 192 and y == 0) or (x == 198 and y in (18, 19)) or x >= 224
    )


def is_internal_ip(text):
    """Adresse interne (refusée) ? Une adresse illisible l'est aussi."""
    raw = str(text).strip().strip("[]").split("%", 1)[0]
    try:
        a = ipaddress.ip_address(raw)
    except ValueError:
        return True
    if a.version == 6:
        if a.ipv4_mapped is not None:  # ::ffff:a.b.c.d
            return _internal_v4(a.ipv4_mapped)
        if a in NAT64:  # DNS64 : l'IPv4 des 32 derniers bits est jugée
            return _internal_v4(ipaddress.IPv4Address(a.packed[12:]))
        if a in NAT64_ANY:  # 64:ff9b:1::/48 (traduction locale) et le reste du préfixe
            return True
        if int(a) >> 32 == 0:  # ::a.b.c.d (compatible IPv4) et ::, ::1
            return int(a) <= 1 or _internal_v4(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF))
        first = int(a) >> 112
        return (first & 0xFE00) == 0xFC00 or (first & 0xFFC0) == 0xFE80 or (first & 0xFF00) == 0xFF00
    return _internal_v4(a)


def _engine_hosts():
    out = []
    try:
        host = urllib.parse.urlsplit(os.environ.get("POAD_STEP_URL", "")).hostname
        if host:
            out.append(host.lower())
    except ValueError:
        pass
    return out


def is_poad_host(host):
    h = host.lower().strip("[]").rstrip(".")
    return any(h == d or h.endswith("." + d) for d in POAD_DOMAINS)


def is_internal_host(host):
    h = host.lower().strip("[]").rstrip(".")
    try:
        ipaddress.ip_address(h.split("%", 1)[0])
        return is_internal_ip(h)
    except ValueError:
        pass
    if h in INTERNAL_NAMES or h in _engine_hosts():
        return True
    if h.endswith((".localhost", ".local", ".internal", ".svc")) or ".svc.cluster.local" in h:
        return True
    return "." not in h  # nom sans point : un service du réseau (engine, db, meta…), jamais public


def _allows_internal():
    # Essais du connecteur seulement (serveur local) : jamais posé par poad, ni réglable par un paramètre (POAD_*)
    return os.environ.get("POAD_GDAL_TEST_ALLOW_INTERNAL") == "1"


def resolve_public(host, port):
    """Adresses du nom, toutes publiques ; sinon Failure. Rend la première adresse à joindre."""
    refused = Failure("Adresse interne refusée (%s) : une source se lit sur internet — réseau privé, lien local, localhost et l'engine lui-même ne sont jamais lus." % host)
    if _allows_internal():
        return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0]
    if is_poad_host(host):
        raise Failure("Adresse refusée (%s) : un projet poad ne se lit pas par son adresse publique ; passez par une étape http-request et un credential, puis « input »." % host)
    if is_internal_host(host):
        raise refused
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise Failure("Nom inconnu : %s." % host) from None
    addrs = [i[4][0] for i in infos]
    if not addrs or any(is_internal_ip(a) for a in addrs):
        raise refused
    return addrs[0]


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        raw = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def shown_url(url):
    """L'adresse telle qu'on peut l'écrire : sans query string ni identifiant."""
    try:
        parts = urllib.parse.urlsplit(url)
        netloc = parts.hostname or ""
        if parts.port:
            netloc += ":%d" % parts.port
        return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        return re.sub(r"[?#].*$", "", url)


class _OneHop(urllib.request.HTTPRedirectHandler):
    """Les redirections ne sont pas suivies par urllib : open_public_url les suit une à une, garde comprise."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _egress_proxies():
    """HTTP_PROXY / HTTPS_PROXY posés par poad (la sortie), ou None."""
    proxies = urllib.request.getproxies()
    if proxies.get("http") and proxies.get("https"):
        return {"http": proxies["http"], "https": proxies["https"]}
    return None


INTERNAL_REFUSED = "Adresse interne refusée (%s) : une source se lit sur internet — réseau privé, lien local, localhost et l'engine lui-même ne sont jamais lus."


def _check_form(host):
    """Seconde barrière, sans résolution (la sortie résout et juge) : nom ou adresse interne, projet poad."""
    if _allows_internal():
        return
    if is_poad_host(host):
        raise Failure("Adresse refusée (%s) : un projet poad ne se lit pas par son adresse publique ; passez par une étape http-request et un credential, puis « input »." % host)
    if is_internal_host(host):
        raise Failure(INTERNAL_REFUSED % host)


def _open_via_egress(current, host, proxies, timeout):
    """Un saut par la sortie. Rend la réponse (redirection comprise) ; refus de la sortie : Failure."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), _OneHop())
    request = urllib.request.Request(current, headers={"User-Agent": "poad-gdal", "Accept-Encoding": "identity"})
    try:
        return opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        code = error.headers.get("X-Poad-Egress-Error") if error.headers else None
        if code == "egress_internal_address":
            error.close()
            raise Failure(INTERNAL_REFUSED % host) from None
        if code:
            error.close()
            raise Failure("Sortie refusée pour %s (%s)." % (shown_url(current), code)) from None
        return error  # 3xx et 4xx du serveur : une réponse comme une autre
    except urllib.error.URLError as error:
        reason = str(getattr(error, "reason", error))
        if "Tunnel connection failed: 403" in reason:
            raise Failure(INTERNAL_REFUSED % host) from None
        if "Tunnel connection failed" in reason:
            raise Failure("Sortie refusée pour %s (%s)." % (shown_url(current), reason.split("failed:", 1)[-1].strip())) from None
        raise Failure("Adresse %s injoignable : %s." % (shown_url(current), reason)) from None
    except (OSError, http.client.HTTPException) as error:
        raise Failure("Adresse %s injoignable : %s." % (shown_url(current), error)) from None


class _Closer:
    def close(self):
        pass


def open_public_url(url, timeout=READ_TIMEOUT):
    """GET d'une adresse publique par la sortie, redirections suivies (chaque saut y repasse). Rend (connexion,
    réponse, adresse finale)."""
    current = url
    proxies = _egress_proxies()
    if proxies is None and not _allows_internal():
        raise Failure("Pas de sortie gardée pour télécharger une adresse (HTTP_PROXY / HTTPS_PROXY absents) : cet engine ne la donne pas à l'étape.")
    for _ in range(MAX_REDIRECTS + 1):
        if proxies is not None:
            try:
                parts = urllib.parse.urlsplit(current)
            except ValueError:
                raise Failure("Adresse illisible : « %s »." % shown_url(current)) from None
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise Failure("Adresse illisible ou non http(s) : « %s »." % shown_url(current))
            if parts.username or parts.password:
                raise Failure("Pas d'identifiant dans l'adresse : téléchargez avec une étape http-request et un credential, puis « input ».")
            _check_form(parts.hostname)
            resp = _open_via_egress(current, parts.hostname, proxies, timeout)
            status = getattr(resp, "status", None) or resp.getcode()
            if status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                location = resp.headers.get("Location")
                resp.close()
                current = urllib.parse.urljoin(current, location)
                info("redirection vers %s" % shown_url(current))
                continue
            if status >= 400:
                resp.close()
                raise Failure("Adresse %s : HTTP %d." % (shown_url(current), status))
            return _Closer(), resp, current
        # Sans sortie : essais du connecteur seulement (serveur local)
        try:
            parts = urllib.parse.urlsplit(current)
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise Failure("Adresse illisible : « %s »." % shown_url(current)) from None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Failure("Adresse illisible ou non http(s) : « %s »." % shown_url(current))
        if parts.username or parts.password:
            raise Failure("Pas d'identifiant dans l'adresse : téléchargez avec une étape http-request et un credential, puis « input ».")
        ip = resolve_public(parts.hostname, port)
        cls = _PinnedHTTPS if parts.scheme == "https" else _PinnedHTTP
        conn = cls(parts.hostname, port, ip, timeout)
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        try:
            conn.request("GET", path, headers={"User-Agent": "poad-gdal", "Accept-Encoding": "identity"})
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as error:
            conn.close()
            raise Failure("Adresse %s injoignable : %s." % (shown_url(current), error)) from None
        if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
            location = resp.headers.get("Location")
            resp.close()
            conn.close()
            current = urllib.parse.urljoin(current, location)
            info("redirection vers %s" % shown_url(current))
            continue
        if resp.status >= 400:
            resp.close()
            conn.close()
            raise Failure("Adresse %s : HTTP %d." % (shown_url(current), resp.status))
        return conn, resp, current
    raise Failure("Trop de redirections (%d au plus)." % MAX_REDIRECTS)


def download(url, dest, max_bytes, deadline):
    """Télécharge `url` dans le fichier `dest` ; borné en taille (max_bytes) et en temps (deadline, time.monotonic()).
    Rend (taille, adresse finale)."""
    if not re.match(r"^https?://", url, re.I):
        raise Failure("Le paramètre « url » doit être une adresse http:// ou https://.")
    conn, resp, final = open_public_url(url)
    started = time.monotonic()
    size = 0
    try:
        announced = resp.headers.get("Content-Length")
        if announced and announced.isdigit() and int(announced) > max_bytes:
            raise Failure("Fichier trop gros : %s annoncés, %s au plus (max_input_mb)." % (human(int(announced)), human(max_bytes)))
        with open(dest, "wb") as out:
            while True:
                if time.monotonic() > deadline:
                    raise Failure("Délai dépassé pendant le téléchargement (max_seconds) : arrêt, fichier partiel supprimé.")
                try:
                    chunk = resp.read(CHUNK)
                except (OSError, http.client.HTTPException) as error:
                    raise Failure("Téléchargement interrompu : %s." % error) from None
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise Failure("Fichier trop gros : plus de %s (max_input_mb) ; téléchargement arrêté, fichier partiel supprimé." % human(max_bytes))
                out.write(chunk)
    except BaseException:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise
    finally:
        resp.close()
        conn.close()
    info("téléchargé : %s, %s en %.1f s" % (shown_url(final), human(size), time.monotonic() - started))
    return size, final


# Objet du Stockage du projet (« <bucket>/<chemin> » : un bucket du projet, ou poad-sources pour un fichier envoyé) :
# demandé à poad par GET $POAD_STEP_URL/object avec le jeton de
# l'étape, jamais par la sortie (un appel à poad n'est pas une sortie) ; le service flows ne sert que l'objet que
# nomme le paramètre object de cette étape.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
OBJECT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,62}/[^\x00-\x1f\x7f\\]+$")


def object_path(name):
    """Valide « <bucket>/<chemin> » (ni .., ni ., ni segment vide). Rend le nom tel quel."""
    name = (name or "").strip()
    parts = name.split("/")
    if not OBJECT_RE.match(name) or len(name) > 960 or any(p in ("", ".", "..") for p in parts[1:]):
        raise Failure("Le paramètre « object » est un objet du Stockage : <bucket>/<chemin> (reçu : « %s »)." % name[:120])
    return name


def download_object(name, dest, max_bytes, deadline):
    """Copie le fichier envoyé `name` dans `dest`, borné en taille et en temps. Rend la taille."""
    url = os.environ.get("POAD_STEP_URL", "").rstrip("/")
    token = os.environ.get("POAD_STEP_TOKEN", "")
    if not url or not token:
        raise Failure("POAD_STEP_URL ou POAD_STEP_TOKEN manquant : le fichier envoyé ne peut pas être demandé à poad.")
    request = urllib.request.Request(url + "/object", headers={"Authorization": "Bearer " + token})
    started = time.monotonic()
    size = 0
    try:
        resp = _DIRECT.open(request, timeout=120)
    except urllib.error.HTTPError as error:
        raise Failure("Objet « %s » : poad a répondu %d%s." % (name, error.code, " (objet absent)" if error.code == 404 else " (refusé : bucket interne, chemin calculé à risque ou étape close)" if error.code in (403, 409) else ""), "not_found" if error.code == 404 else None) from None
    except (urllib.error.URLError, OSError) as error:
        raise Failure("Objet « %s » : poad injoignable (%s)." % (name, getattr(error, "reason", error))) from None
    try:
        announced = resp.headers.get("Content-Length")
        if announced and announced.isdigit() and int(announced) > max_bytes:
            raise Failure("Fichier trop gros : %s, %s au plus (max_input_mb)." % (human(int(announced)), human(max_bytes)))
        with open(dest, "wb") as out:
            while True:
                if time.monotonic() > deadline:
                    raise Failure("Délai dépassé pendant la lecture du fichier envoyé (max_seconds).")
                chunk = resp.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise Failure("Fichier trop gros : plus de %s (max_input_mb)." % human(max_bytes))
                out.write(chunk)
    except BaseException:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise
    finally:
        resp.close()
    info("fichier envoyé %s : %s en %.1f s" % (name, human(size), time.monotonic() - started))
    return size


def human(size):
    for unit in ("o", "Kio", "Mio", "Gio"):
        if size < 1024 or unit == "Gio":
            return ("%d %s" % (size, unit)) if unit == "o" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return str(size)
