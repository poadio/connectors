#!/usr/bin/env python3
# Connecteur source-read : lit une source (json, geojson, csv, jsonl, ics, xlsx, ods, xml, kml, kmz, gpx), garde les
# colonnes déclarées, convertit chaque valeur (transform) et rend une ligne JSON par ligne.
#
# D'où viennent les octets (un seul des trois) :
#   input   fichier reçu d'une étape précédente (/files/in/<étape>/<nom>) ;
#   object  objet du bucket système poad-sources (fichier envoyé) : lu en flux
#           par GET $POAD_STEP_URL/object, avec le jeton de l'étape (flows 0.10+) ;
#   url     adresse http(s), lue en flux (headers : en-têtes sans secret).
# Un fichier compressé en gzip est reconnu à ses premiers octets et décompressé
# à la volée.
#
# Un lecteur par format, dans son module (readers/<format>.py), même contrat pour tous (readers/base.py) : des
# lignes en flux, mémoire bornée, bibliothèque standard seulement. Options d'un format : paramètre « options »
# (objet JSON : bloc origin.<format> de la déclaration d'une source).
#
# Où vont les lignes :
#   sans « load » : rows.jsonl, fichier d'étape (plafonné par l'exécuteur) ;
#   avec « load » (identifiant de l'exécution) et le credential project-db :
#           COPY … FROM STDIN dans _poad.source_rows, dans une transaction (les
#           lignes d'une tentative précédente de la même exécution sont retirées
#           d'abord). Aucun fichier intermédiaire : la mémoire tient en un
#           élément et un tampon d'envoi, quelle que soit la taille de la source.
#           Le client Postgres est ici (protocole v3, SCRAM-SHA-256 / md5,
#           TLS si PGSSLMODE le demande) : le mot de passe ne quitte pas la
#           mémoire du processus, ni ligne de commande ni journal.
#   avec « sample » (nombre de lignes) : l'échantillon, rendu dans la sortie de l'étape, sans fichier ni base —
#           les premières lignes telles que lues (avant les colonnes), les champs vus, ce que le lecteur a trouvé
#           (feuilles d'un classeur, chemin des enregistrements d'un XML…). Borné en lignes, en octets rendus
#           (512 Kio) et en temps (sample_seconds, 30 s par défaut). La garde des adresses s'applique aussi.
#
# Monté en /poad/run.sh (les lecteurs en /poad/readers/) et lancé par « python3 -I -u /poad/run.sh » (voir
# fiche.json). Bibliothèque standard seulement : aucune dépendance installée.
#
# Le résultat est rendu comme le fait lib/poad-step.sh (même contrat HTTP) :
#   POST $POAD_STEP_URL/result   { "output": … } ou { "error": { "message": … } }
# rows.jsonl est écrit dans $POAD_FILES_OUT (relevé par l'exécuteur à la fin de
# l'étape) ; sans ce dossier, il est déposé par PUT $POAD_STEP_URL/files/rows.jsonl.
#
# Journal : avancement sur stdout (info), avertissements et erreurs sur stderr (warn). Jamais de valeur lue
# dans le fichier, jamais de jeton.

import base64
import csv
import datetime
import gzip
import hashlib
import hmac
import http.client
import ipaddress
import io
import json
import math
import os
import re
import select
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib as _zlib

# Les lecteurs sont à côté du script (python3 -I n'ajoute pas son dossier au chemin des modules)
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from readers import OPTION_FORMATS, READERS, parse_options, read_with  # noqa: E402
from readers.base import Context, Failure, info, log  # noqa: E402
from readers.csvfile import csv_position  # noqa: E402,F401
from readers.paths import MISSING, parse_path, resolve  # noqa: E402,F401

OUTPUT_NAME = "rows.jsonl"
MAX_EXAMPLES = 20  # exemples de problèmes rendus dans le résultat
PREVIEW_CHARS = 80  # longueur d'une valeur citée dans un exemple
LARGE_OUTPUT_BYTES = 50 << 20  # au-delà, le fichier dépasse la taille par défaut d'un fichier d'étape
PROGRESS_EVERY = 50000
HEAD_BYTES = 1 << 16  # début de la source gardé pour deviner le séparateur CSV et la forme du JSON
READ_TIMEOUT = 120  # secondes sans recevoir un octet de l'origine : abandon
COPY_CHUNK = 1 << 20  # lignes envoyées à Postgres par paquets d'un Mio
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
SAMPLE_MAX_ROWS = 1000
SAMPLE_OUTPUT_BYTES = 512 << 10  # lignes rendues par l'échantillon (la sortie d'une étape est plafonnée à 1 Mio)
SAMPLE_SECONDS = 30
SAMPLE_VALUE_CHARS = 2000  # une valeur de texte plus longue est coupée dans l'échantillon

FORMATS = tuple(READERS)
TRANSFORMS = ("text", "trim", "number", "integer", "boolean", "date", "geojson", "json")
COLUMN_KEYS = ("from", "transform")
CSV_KEYS = ("delimiter", "header", "encoding", "quote")
GEOMETRY_TYPES = ("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon", "GeometryCollection")
FEATURE_MEMBERS = ("id", "type", "bbox")  # membres de la Feature, lus si la propriété du même nom manque


# ---------------------------------------------------------------------------
# Rappel de poad (même contrat que lib/poad-step.sh)


class SendError(Exception):
    pass


def _step_url():
    url = os.environ.get("POAD_STEP_URL", "")
    token = os.environ.get("POAD_STEP_TOKEN", "")
    if not url:
        raise SendError("variable POAD_STEP_URL manquante : impossible de rendre le résultat à poad")
    if not token:
        raise SendError("variable POAD_STEP_TOKEN manquante : impossible de rendre le résultat à poad")
    return url.rstrip("/"), token


def _send(method, path, body, content_type, length=None):
    base, token = _step_url()
    headers = {"Authorization": "Bearer " + token, "Content-Type": content_type}
    if length is not None:
        headers["Content-Length"] = str(length)
    last = None
    for attempt in range(3):
        if attempt and hasattr(body, "seek"):
            body.seek(0)
        request = urllib.request.Request(base + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                response.read()
                return
        except urllib.error.HTTPError as error:
            # Une réponse de poad : la refaire ne changerait rien
            raise SendError("poad a répondu %d à %s %s" % (error.code, method, path)) from None
        except (urllib.error.URLError, OSError) as error:
            last = error
            time.sleep(1 + attempt)
    raise SendError("appel %s %s impossible : %s" % (method, path, getattr(last, "reason", last)))


def send_output(value):
    body = json.dumps({"output": value}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _send("POST", "/result", body, "application/json")


def send_file(path, name):
    with open(path, "rb") as handle:
        _send("PUT", "/files/" + name, handle, "application/octet-stream", os.path.getsize(path))


def report_failure(message):
    log("erreur : " + message)
    try:
        body = json.dumps({"error": {"message": message}}, ensure_ascii=False).encode("utf-8")
        _send("POST", "/result", body, "application/json")
    except SendError as error:
        log("poad-step: " + str(error))
        log("poad-step: l'erreur n'a pas pu être transmise à poad")


# ---------------------------------------------------------------------------
# Transformations (catalogue fermé)


class Unconvertible(Exception):
    pass


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


_SPACES_RE = re.compile(r"[\s  ']")
_NUMBER_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
_INTEGER_RE = re.compile(r"[+-]?\d+")


def to_number(value):
    if isinstance(value, bool):
        raise Unconvertible("booléen, pas un nombre")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise Unconvertible("nombre infini")
        return value
    if not isinstance(value, str):
        raise Unconvertible("pas un nombre")
    text = _SPACES_RE.sub("", value)
    if text == "":
        return None
    # Virgule décimale (« 12,5 ») ; avec un point aussi, la virgule sépare les milliers (« 1,234.5 »)
    if "," in text:
        text = text.replace(",", "") if "." in text else text.replace(",", ".")
    if _INTEGER_RE.fullmatch(text):
        return int(text)
    if not _NUMBER_RE.fullmatch(text):
        raise Unconvertible("pas un nombre")
    number = float(text)
    if not math.isfinite(number):
        raise Unconvertible("nombre hors limites")
    return number


def to_integer(value):
    number = to_number(value)
    if number is None or isinstance(number, int):
        return number
    if not number.is_integer():
        raise Unconvertible("nombre non entier")
    return int(number)


_TRUE = {"true", "vrai", "oui", "yes", "o", "y", "t", "1", "on"}
_FALSE = {"false", "faux", "non", "no", "n", "f", "0", "off"}


def to_boolean(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "":
            return None
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
    raise Unconvertible("pas un booléen")


_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_SLASH_YMD_RE = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})")
_DMY_RE = re.compile(r"(\d{1,2})[/.](\d{1,2})[/.](\d{4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?")
_ISO_DATETIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(\.\d+)?(Z|z|[+-]\d{2}(?::?\d{2})?)?")


def _iso_datetime(moment):
    if moment.tzinfo is not None:
        moment = moment.astimezone(datetime.timezone.utc)
        return moment.replace(tzinfo=None).isoformat() + "Z"
    return moment.isoformat()


def to_date(value):
    if not isinstance(value, str):
        raise Unconvertible("pas une date")
    text = value.strip()
    if text == "":
        return None
    try:
        match = _ISO_DATE_RE.fullmatch(text)
        if match:
            return datetime.date(int(match[1]), int(match[2]), int(match[3])).isoformat()
        match = _SLASH_YMD_RE.fullmatch(text)
        if match:
            return datetime.date(int(match[1]), int(match[2]), int(match[3])).isoformat()
        match = _DMY_RE.fullmatch(text)
        if match:
            day = datetime.date(int(match[3]), int(match[2]), int(match[1]))
            if match[4] is None:
                return day.isoformat()
            moment = datetime.datetime(day.year, day.month, day.day, int(match[4]), int(match[5]), int(match[6] or 0))
            return moment.isoformat()
        match = _ISO_DATETIME_RE.fullmatch(text)
        if match:
            fraction = (match[3] or "")[:7]  # 6 chiffres au plus
            zone = match[4] or ""
            if zone in ("Z", "z"):
                zone = "+00:00"
            elif len(zone) == 3:
                zone += ":00"
            elif len(zone) == 5:
                zone = zone[:3] + ":" + zone[3:]
            clock = match[2] if len(match[2]) == 8 else match[2] + ":00"
            if fraction:
                fraction = fraction.ljust(7, "0")
            return _iso_datetime(datetime.datetime.fromisoformat(match[1] + "T" + clock + fraction + zone))
    except ValueError:
        raise Unconvertible("date impossible") from None
    raise Unconvertible("date non reconnue (attendu : AAAA-MM-JJ, JJ/MM/AAAA ou date-heure ISO)")


def _is_geometry(value, depth=0):
    if not isinstance(value, dict) or value.get("type") not in GEOMETRY_TYPES:
        return False
    if value["type"] == "GeometryCollection":
        return depth < 8 and isinstance(value.get("geometries"), list) and all(_is_geometry(g, depth + 1) for g in value["geometries"])
    return isinstance(value.get("coordinates"), list)


def to_geojson(value):
    if isinstance(value, str):
        if value.strip() == "":
            return None
        try:
            value = json.loads(value)
        except ValueError:
            raise Unconvertible("texte qui n'est pas du GeoJSON") from None
    if value is None:
        return None
    if isinstance(value, dict) and value.get("type") == "Feature":
        value = value.get("geometry")
        if value is None:
            return None
    if not _is_geometry(value):
        raise Unconvertible("pas une géométrie GeoJSON")
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:
        raise Unconvertible("coordonnée non finie") from None


def to_text(value):
    return _text(value)


def to_trim(value):
    text = _text(value).strip()
    return text if text else None


def keep(value):
    return value


TRANSFORM_FUNCTIONS = {
    None: keep,
    "json": keep,
    "text": to_text,
    "trim": to_trim,
    "number": to_number,
    "integer": to_integer,
    "boolean": to_boolean,
    "date": to_date,
    "geojson": to_geojson,
}


# ---------------------------------------------------------------------------
# Paramètres


def env(name):
    value = os.environ.get(name, "")
    return value if value.strip() else None


def parse_json_param(name, text):
    try:
        return json.loads(text)
    except ValueError as error:
        raise Failure("Le paramètre « %s » n'est pas du JSON valide : %s." % (name, error)) from None


class Column:
    __slots__ = ("name", "source", "paths", "transform", "convert", "csv_index")

    def __init__(self, name, source, paths, transform):
        self.name = name
        self.source = source
        self.paths = paths  # chemins essayés dans l'ordre (JSON, GeoJSON)
        self.transform = transform
        self.convert = TRANSFORM_FUNCTIONS[transform]
        self.csv_index = None


def parse_columns(text, fmt, sample=False):
    if text is None and sample:
        return []
    if text is None:
        raise Failure("Aucune colonne déclarée : le paramètre « columns » est obligatoire.")
    raw = parse_json_param("columns", text)
    if not isinstance(raw, dict):
        raise Failure("Le paramètre « columns » doit être un objet { \"colonne\": { \"from\": \"chemin\" } }.")
    if not raw:
        raise Failure("Aucune colonne déclarée : « columns » est vide.")
    columns = []
    for name, spec in raw.items():
        if not name.strip():
            raise Failure("Une colonne de « columns » a un nom vide.")
        if not isinstance(spec, dict):
            raise Failure("La colonne « %s » doit être un objet { \"from\": …, \"transform\": … }." % name)
        unknown = sorted(set(spec) - set(COLUMN_KEYS))
        if unknown:
            log("colonne « %s » : clé(s) ignorée(s) : %s" % (name, ", ".join(unknown)))
        source = spec.get("from", name)
        if source is None:
            source = name
        transform = spec.get("transform")
        if transform is not None and transform not in TRANSFORMS:
            raise Failure("La colonne « %s » demande une transformation inconnue : « %s » (connues : %s)." % (name, transform, ", ".join(TRANSFORMS)))
        if isinstance(source, bool) or not isinstance(source, (str, int)):
            raise Failure("La colonne « %s » : « from » doit être un chemin (texte) ou, en CSV, un numéro de colonne." % name)
        if fmt == "csv":
            paths = None
        else:
            if isinstance(source, int):
                path = [source]
            else:
                try:
                    path = parse_path(source)
                except ValueError as error:
                    raise Failure("La colonne « %s » : %s." % (name, error)) from None
            paths = [path]
            if fmt == "geojson" and path[0] not in ("properties", "geometry"):
                # Raccourci : « nom » vaut « properties.nom » ; « id », « type », « bbox » : la propriété, sinon la Feature
                paths = [["properties"] + path] + ([path] if path[0] in FEATURE_MEMBERS else [])
        columns.append(Column(name, source, paths, transform))
    return columns


def parse_csv_options(text):
    options = {"delimiter": None, "header": True, "encoding": "utf-8", "quote": '"'}
    if text is None:
        return options
    raw = parse_json_param("csv", text)
    if not isinstance(raw, dict):
        raise Failure("Le paramètre « csv » doit être un objet, par exemple { \"delimiter\": \";\", \"header\": true }.")
    unknown = sorted(set(raw) - set(CSV_KEYS))
    if unknown:
        log("csv : clé(s) ignorée(s) : %s" % ", ".join(unknown))
    delimiter = raw.get("delimiter")
    if delimiter is not None:
        if delimiter in ("\\t", "tab", "tabulation"):
            delimiter = "\t"
        if not isinstance(delimiter, str) or len(delimiter) != 1 or delimiter in ('"', "\r", "\n"):
            raise Failure("csv.delimiter doit être un seul caractère (« , », « ; », « \\t »…).")
        options["delimiter"] = delimiter
    header = raw.get("header", True)
    if not isinstance(header, bool):
        raise Failure("csv.header doit valoir true ou false.")
    options["header"] = header
    encoding = raw.get("encoding", "utf-8")
    if not isinstance(encoding, str):
        raise Failure("csv.encoding doit être un nom d'encodage (utf-8, windows-1252, latin-1…).")
    try:
        import codecs

        codecs.lookup(encoding)
    except LookupError:
        raise Failure("csv.encoding : encodage inconnu « %s »." % encoding) from None
    options["encoding"] = encoding
    quote = raw.get("quote", '"')
    if not isinstance(quote, str) or len(quote) != 1:
        raise Failure("csv.quote doit être un seul caractère.")
    options["quote"] = quote
    return options


def input_path(text):
    base = os.environ.get("POAD_FILES_IN") or "/files/in"
    if text is None:
        raise Failure("Le paramètre « input » est obligatoire (chemin du fichier sous /files/in, par exemple telecharger/source.json).")
    relative = text.strip()
    for prefix in (base.rstrip("/") + "/", "/files/in/"):
        if relative.startswith(prefix):
            relative = relative[len(prefix):]
    if relative.startswith("/") or "\\" in relative or "\0" in relative or ".." in relative.split("/"):
        raise Failure("Chemin de fichier refusé : « %s » (chemin relatif à /files/in, sans « .. »)." % text)
    root = os.path.realpath(base)
    path = os.path.realpath(os.path.join(root, relative))
    if not path.startswith(root + os.sep):
        raise Failure("Chemin de fichier refusé : « %s »." % text)
    if not os.path.isfile(path):
        available = []
        for folder, _dirs, names in os.walk(root):
            for name in sorted(names):
                available.append(os.path.relpath(os.path.join(folder, name), root))
                if len(available) >= 20:
                    break
        hint = " Fichiers reçus : %s." % ", ".join(sorted(available)) if available else " Aucun fichier reçu : l'étape qui le produit doit être placée avant celle-ci."
        raise Failure("Fichier introuvable : « %s »." % relative + hint)
    return path


# ---------------------------------------------------------------------------
# Origine : un flux d'octets, lu une seule fois, dont le début est gardé


class _Chain(io.RawIOBase):
    """Rend d'abord `prefix`, puis la suite de `rest` (un objet qui a read)."""

    def __init__(self, prefix, rest):
        self.prefix = memoryview(prefix)
        self.rest = rest

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.prefix.nbytes:
            n = min(len(buffer), self.prefix.nbytes)
            buffer[:n] = self.prefix[:n]
            self.prefix = self.prefix[n:]
            return n
        if self.rest is None:
            return 0
        data = self.rest.read(len(buffer))
        if not data:
            return 0
        buffer[: len(data)] = data
        return len(data)


def _read_head(stream, size=HEAD_BYTES):
    parts = []
    left = size
    while left > 0:
        chunk = stream.read(left)
        if not chunk:
            break
        parts.append(chunk)
        left -= len(chunk)
    return b"".join(parts)


class Source:
    """La source ouverte : `head` (premiers octets, décompressés), `label` (pour le journal), `size` (ou None)."""

    def __init__(self, stream, label, size, closer=None, path=None):
        self.label = label
        self.size = size
        self._closer = closer
        self.path = path  # fichier local (fichier d'une étape précédente) : une archive zip s'y lit en place
        head = _read_head(stream, 2)
        self.compressed = head[:2] == b"\x1f\x8b"
        if self.compressed:
            stream = gzip.GzipFile(fileobj=io.BufferedReader(_Chain(head, stream), 1 << 20), mode="rb")
            head = b""
        self.head = head + _read_head(stream, HEAD_BYTES - len(head))
        self._rest = stream
        self._opened = False

    def text(self, encoding, newline=""):
        """Le flux entier, en texte ; une seule lecture possible."""
        if self._opened:
            raise Failure("source déjà lue")
        self._opened = True
        raw = io.BufferedReader(_Chain(self.head, self._rest), 1 << 20)
        return io.TextIOWrapper(raw, encoding=encoding, newline=newline)

    def binary(self):
        """Le flux entier, en octets (décompressé) ; une seule lecture possible."""
        if self._opened:
            raise Failure("source déjà lue")
        self._opened = True
        return io.BufferedReader(_Chain(self.head, self._rest), 1 << 20)

    def head_text(self, encoding):
        """Le début, en texte (le dernier caractère peut-être coupé est écarté)."""
        return self.head.decode(encoding, errors="ignore")

    def close(self):
        if self._closer:
            try:
                self._closer()
            except OSError:
                pass


def _http_failure(what, error):
    if isinstance(error, urllib.error.HTTPError):
        return Failure("%s : HTTP %d%s." % (what, error.code, " (objet introuvable : envoyez le fichier de nouveau)" if error.code == 404 and what.startswith("Fichier envoyé") else ""))
    return Failure("%s injoignable : %s." % (what, getattr(error, "reason", error)))



# ---------------------------------------------------------------------------
# Garde de l'adresse d'une source (mêmes règles que meta : services/meta/src/source-sample.ts)
#
# Une source se lit sur internet : réseau privé, lien local, boucle locale, l'engine et le cluster ne sont jamais
# lus, même si la déclaration le demande. Le nom est résolu ICI, chaque adresse jugée, puis la connexion part vers
# une adresse VÉRIFIÉE (pas de seconde résolution : pas de « rebinding » DNS) ; en https, le certificat est vérifié
# sur le nom d'origine (SNI et Host aussi). Chaque redirection repasse par la garde.

MAX_REDIRECTS = 5
INTERNAL_NAMES = ("localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes", "kubernetes.default", "metadata.google.internal", "metadata")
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
        if a in NAT64:  # DNS64 d'un réseau en IPv6 seul : l'IPv4 des 32 derniers bits est jugée
            return _internal_v4(ipaddress.IPv4Address(a.packed[12:]))
        if a in NAT64_ANY:  # 64:ff9b:1::/48 (traduction locale) et le reste du préfixe : refusés
            return True
        if int(a) >> 32 == 0:  # ::a.b.c.d (compatible IPv4) et ::, ::1
            return int(a) <= 1 or _internal_v4(ipaddress.IPv4Address(int(a) & 0xFFFFFFFF))
        first = int(a) >> 112
        return (first & 0xFE00) == 0xFC00 or (first & 0xFFC0) == 0xFE80 or (first & 0xFF00) == 0xFF00
    return _internal_v4(a)


def _engine_hosts():
    out = []
    for name in ("POAD_STEP_URL",):
        try:
            host = urllib.parse.urlsplit(os.environ.get(name, "")).hostname
            if host:
                out.append(host.lower())
        except ValueError:
            pass
    return out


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


def _guard_allows_internal():
    # Essais du connecteur seulement (serveur local) : jamais posé par poad, ni réglable depuis une déclaration
    return os.environ.get("POAD_SOURCE_READ_TEST_ALLOW_INTERNAL") == "1"


def resolve_public(host, port):
    """Adresses du nom, toutes publiques ; sinon Failure. Rend la première adresse à joindre."""
    refused = Failure("Adresse interne refusée (%s) : une source se lit sur internet — réseau privé, lien local, localhost et l'engine lui-même ne sont jamais lus." % host)
    if _guard_allows_internal():
        return socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0]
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
        # SNI et vérification du certificat sur le nom d'origine, connexion vers l'adresse vérifiée
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _Response:
    """Réponse lue en flux (read, headers, close) : ce qu'attend Source."""

    def __init__(self, conn, resp):
        self._conn = conn
        self._resp = resp
        self.headers = resp.headers
        self.status = resp.status

    def read(self, n=-1):
        return self._resp.read(n) if n is not None and n >= 0 else self._resp.read()

    def read1(self, n=-1):
        return self._resp.read1(n) if n is not None and n >= 0 else self._resp.read1()

    def readinto(self, b):
        return self._resp.readinto(b)

    def close(self):
        try:
            self._resp.close()
        finally:
            self._conn.close()


def open_public_url(url, headers, timeout):
    """GET d'une adresse publique, redirections suivies (garde à chaque saut) ; HTTPError au-delà de 399."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(current)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise Failure("Adresse illisible ou non http(s) : « %s »." % re.sub(r"\?.*$", "", current))
        if parts.username or parts.password:
            raise Failure("Pas d'identifiant dans l'adresse : utilisez un credential.")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = resolve_public(parts.hostname, port)
        cls = _PinnedHTTPS if parts.scheme == "https" else _PinnedHTTP
        conn = cls(parts.hostname, port, ip, timeout)
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
            location = resp.headers.get("Location")
            resp.close()
            conn.close()
            current = urllib.parse.urljoin(current, location)
            continue
        if resp.status >= 400:
            code = resp.status
            resp.close()
            conn.close()
            raise urllib.error.HTTPError(re.sub(r"\?.*$", "", current), code, "HTTP %d" % code, resp.headers, None)
        return _Response(conn, resp)
    raise Failure("Trop de redirections (%d au plus)." % MAX_REDIRECTS)


def open_source():
    given = [name for name in ("SOURCE_INPUT", "SOURCE_OBJECT", "SOURCE_URL") if env(name) is not None]
    if not given:
        raise Failure("Rien à lire : donnez « input » (fichier d'une étape précédente), « object » (fichier envoyé) ou « url » (adresse http(s)).")
    if len(given) > 1:
        raise Failure("Une seule origine à la fois : « input », « object » ou « url » (reçu : %s)." % ", ".join(name[7:].lower() for name in given))
    if given[0] == "SOURCE_INPUT":
        path = input_path(env("SOURCE_INPUT"))
        handle = open(path, "rb")
        shown = os.path.relpath(path, os.path.realpath(os.environ.get("POAD_FILES_IN") or "/files/in"))
        return Source(handle, shown, os.path.getsize(path), handle.close, path)
    if given[0] == "SOURCE_OBJECT":
        name = env("SOURCE_OBJECT").strip()
        if not re.fullmatch(r"poad-sources/[^\0]+", name) or ".." in name.split("/"):
            raise Failure("Le paramètre « object » est le chemin d'un fichier envoyé : poad-sources/<chemin> (reçu : « %s »)." % name)
        base, token = _step_url()
        request = urllib.request.Request(base + "/object", headers={"Authorization": "Bearer " + token})
        try:
            response = urllib.request.urlopen(request, timeout=READ_TIMEOUT)
        except (urllib.error.URLError, OSError) as error:
            raise _http_failure("Fichier envoyé « %s »" % name, error) from None
        size = response.headers.get("Content-Length")
        return Source(response, name, int(size) if size and size.isdigit() else None, response.close)
    url = env("SOURCE_URL").strip()
    if not re.match(r"^https?://", url, re.I):
        raise Failure("Le paramètre « url » doit être une adresse http:// ou https://.")
    headers = {"User-Agent": "poad-source-read"}
    if env("SOURCE_HEADERS") is not None:
        raw = parse_json_param("headers", env("SOURCE_HEADERS"))
        if not isinstance(raw, dict) or any(not isinstance(k, str) or not isinstance(v, (str, int, float)) for k, v in raw.items()):
            raise Failure("Le paramètre « headers » est un objet { \"En-tête\": \"valeur\" }.")
        headers.update({k: str(v) for k, v in raw.items()})
    shown = re.sub(r"\?.*$", "", url)  # sans les paramètres : jamais dans le journal
    try:
        response = open_public_url(url, headers, READ_TIMEOUT)
    except ValueError:
        raise Failure("Adresse illisible : « %s »." % shown) from None
    except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
        raise _http_failure("Adresse %s" % shown, error) from None
    size = response.headers.get("Content-Length")
    return Source(response, shown, int(size) if size and size.isdigit() else None, response.close)


# ---------------------------------------------------------------------------
# Problèmes : comptés tous, quelques exemples gardés


class Problems:
    def __init__(self):
        self.count = 0
        self.examples = []
        self.by_column = {}

    def add(self, row, column, value, message):
        self.count += 1
        key = column or "(ligne)"
        self.by_column[key] = self.by_column.get(key, 0) + 1
        if len(self.examples) < MAX_EXAMPLES:
            if isinstance(value, str):
                preview = value
            else:
                try:
                    preview = json.dumps(value, ensure_ascii=False)
                except ValueError:
                    preview = repr(value)
            if len(preview) > PREVIEW_CHARS:
                preview = preview[:PREVIEW_CHARS] + "…"
            example = {"row": row}
            if column is not None:
                example["column"] = column
            example["value"] = preview
            example["message"] = message
            self.examples.append(example)


# ---------------------------------------------------------------------------
# Client Postgres minimal (protocole v3) : connexion, requête simple, COPY FROM STDIN.
# Connexion d'après les variables du credential project-db : PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD,
# PGSSLMODE. Le mot de passe ne sert qu'à l'authentification et n'apparaît dans aucun message.


class PgError(Exception):
    def __init__(self, fields):
        self.fields = fields
        message = fields.get("M", "erreur inconnue")
        for key, label in (("D", "détail"), ("H", "conseil")):
            if fields.get(key):
                message += " (%s : %s)" % (label, fields[key])
        super().__init__(message)


class Pg:
    def __init__(self, timeout=30):
        host = os.environ.get("PGHOST") or ""
        if not host:
            raise Failure("Identifiant PostgreSQL manquant pour « load » : l'étape doit nommer le credential project-db.")
        port = int(os.environ.get("PGPORT") or 5432)
        self.user = os.environ.get("PGUSER") or ""
        self.password = os.environ.get("PGPASSWORD") or ""
        database = os.environ.get("PGDATABASE") or self.user
        sslmode = (os.environ.get("PGSSLMODE") or "prefer").lower()
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
        except OSError as error:
            raise Failure("Base du projet injoignable (%s:%d) : %s." % (host, port, error)) from None
        if sslmode != "disable":
            sock.sendall(struct.pack("!ii", 8, 80877103))
            answer = sock.recv(1)
            if answer == b"S":
                context = ssl.create_default_context()
                if sslmode in ("require", "prefer", "allow", "verify-ca"):
                    context.check_hostname = False
                if sslmode in ("require", "prefer", "allow"):
                    context.verify_mode = ssl.CERT_NONE
                sock = context.wrap_socket(sock, server_hostname=host)
            elif sslmode in ("require", "verify-ca", "verify-full"):
                raise Failure("La base du projet refuse TLS (PGSSLMODE=%s)." % sslmode)
        sock.settimeout(None)
        self.sock = sock
        self.buffer = bytearray()
        params = {"user": self.user, "database": database, "application_name": os.environ.get("PGAPPNAME") or "poad-source-read", "client_encoding": "UTF8"}
        body = struct.pack("!i", 196608) + b"".join(k.encode() + b"\0" + v.encode() + b"\0" for k, v in params.items()) + b"\0"
        sock.sendall(struct.pack("!i", len(body) + 4) + body)
        self._authenticate()

    # --- messages
    def _recv(self, size):
        while len(self.buffer) < size:
            chunk = self.sock.recv(max(65536, size - len(self.buffer)))
            if not chunk:
                raise Failure("La base du projet a fermé la connexion.")
            self.buffer += chunk
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def message(self):
        kind, length = struct.unpack("!ci", self._recv(5))
        return kind, self._recv(length - 4)

    def send(self, kind, body=b""):
        self.sock.sendall(kind + struct.pack("!i", len(body) + 4) + body)

    @staticmethod
    def _fields(body):
        fields = {}
        for part in body.split(b"\0"):
            if part:
                fields[chr(part[0])] = part[1:].decode("utf-8", "replace")
        return fields

    # --- authentification
    def _authenticate(self):
        nonce = server_signature = client_first = None
        while True:
            kind, body = self.message()
            if kind == b"E":
                raise Failure("Connexion à la base refusée : %s." % self._fields(body).get("M", "erreur inconnue"))
            if kind == b"Z":
                return
            if kind != b"R":
                continue  # S (paramètres), K (clé d'annulation), N (avis)
            code = struct.unpack("!i", body[:4])[0]
            if code == 0:
                continue
            if code == 3:
                self.send(b"p", self.password.encode() + b"\0")
            elif code == 5:
                inner = hashlib.md5((self.password + self.user).encode()).hexdigest()
                self.send(b"p", b"md5" + hashlib.md5(inner.encode() + body[4:8]).hexdigest().encode() + b"\0")
            elif code == 10:
                mechanisms = [m.decode() for m in body[4:].split(b"\0") if m]
                if "SCRAM-SHA-256" not in mechanisms:
                    raise Failure("Authentification de la base non prise en charge : %s." % ", ".join(mechanisms))
                nonce = base64.b64encode(os.urandom(18)).decode()
                client_first = "n=,r=" + nonce
                first = ("n,," + client_first).encode()
                self.send(b"p", b"SCRAM-SHA-256\0" + struct.pack("!i", len(first)) + first)
            elif code == 11:
                server_first = body[4:].decode()
                parts = dict(item.split("=", 1) for item in server_first.split(","))
                if not parts.get("r", "").startswith(nonce):
                    raise Failure("Authentification de la base : réponse SCRAM invalide.")
                salted = hashlib.pbkdf2_hmac("sha256", self.password.encode(), base64.b64decode(parts["s"]), int(parts["i"]))
                client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
                stored_key = hashlib.sha256(client_key).digest()
                without_proof = "c=biws,r=" + parts["r"]
                auth_message = (client_first + "," + server_first + "," + without_proof).encode()
                signature = hmac.new(stored_key, auth_message, hashlib.sha256).digest()
                proof = bytes(a ^ b for a, b in zip(client_key, signature))
                server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
                server_signature = base64.b64encode(hmac.new(server_key, auth_message, hashlib.sha256).digest()).decode()
                self.send(b"p", (without_proof + ",p=" + base64.b64encode(proof).decode()).encode())
            elif code == 12:
                final = dict(item.split("=", 1) for item in body[4:].decode().split(","))
                if final.get("v") != server_signature:
                    raise Failure("Authentification de la base : signature du serveur invalide.")
            else:
                raise Failure("Authentification de la base non prise en charge (code %d)." % code)

    # --- requêtes
    def _until_ready(self):
        error = None
        while True:
            kind, body = self.message()
            if kind == b"E" and error is None:
                error = PgError(self._fields(body))
            elif kind == b"Z":
                if error:
                    raise error
                return
            elif kind == b"G":
                # COPY inattendu : terminé sans données
                self.send(b"f", b"COPY inattendu\0")

    def execute(self, query):
        self.send(b"Q", query.encode() + b"\0")
        self._until_ready()

    def copy_in(self, query, chunks):
        """COPY … FROM STDIN : `chunks` rend des octets ; une erreur de la base arrête l'envoi tôt."""
        self.send(b"Q", query.encode() + b"\0")
        while True:
            kind, body = self.message()
            if kind == b"G":
                break
            if kind == b"E":
                error = PgError(self._fields(body))
                self._until_ready_after_error()
                raise error
        try:
            for chunk in chunks:
                self.send(b"d", chunk)
                # La base a-t-elle déjà répondu (erreur sur une ligne) ? Sans attendre.
                if select.select([self.sock], [], [], 0)[0] or self.buffer:
                    kind, body = self.message()
                    if kind == b"E":
                        error = PgError(self._fields(body))
                        self._until_ready_after_error()
                        raise error
        except PgError:
            raise
        except BaseException as error:
            # Échec de la lecture de la source : le COPY est annulé, la transaction aussi
            message = str(error) or type(error).__name__
            self.send(b"f", message.encode("utf-8", "replace")[:1000] + b"\0")
            try:
                self._until_ready()
            except PgError:
                pass
            raise
        self.send(b"c")
        self._until_ready()

    def _until_ready_after_error(self):
        while True:
            kind, _body = self.message()
            if kind == b"Z":
                return

    def close(self):
        try:
            self.send(b"X")
            self.sock.close()
        except OSError:
            pass


def literal(text):
    return "'" + text.replace("'", "''") + "'"


# ---------------------------------------------------------------------------
# Programme


def convert_rows(source, columns, fmt, problems):
    """Rend chaque ligne de sortie (dict ordonné par colonnes déclarées), avec son rang dans la source."""
    is_csv = fmt == "csv"
    for number, item in source:
        row = {}
        for column in columns:
            if is_csv:
                index = column.csv_index
                raw = item[index] if index < len(item) else None
                if raw == "":
                    raw = None  # en CSV, un champ vide vaut null
            else:
                raw = MISSING
                for path in column.paths:
                    raw = resolve(item, path)
                    if raw is not MISSING:
                        break
                if raw is MISSING:
                    raw = None
            if raw is None:
                row[column.name] = None
                continue
            try:
                row[column.name] = column.convert(raw)
            except Unconvertible as error:
                row[column.name] = None
                problems.add(number, column.name, raw, str(error))
        yield number, row


def max_rss_bytes():
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024
    except (ImportError, OSError):
        return None


def mib(size):
    return "%.1f Mio" % (size / 1048576)


_NUL_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\u0000")


def serialize(number, row, problems):
    """La ligne en JSON (une ligne de texte : les caractères de contrôle sont échappés par json)."""
    try:
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except ValueError:
        # Une valeur gardée telle quelle (json) contient un nombre infini
        for name, value in row.items():
            try:
                json.dumps(value, allow_nan=False)
            except ValueError:
                row[name] = None
                problems.add(number, name, "…", "nombre non fini dans la valeur")
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
    if "\\u0000" in line:
        # jsonb refuse le caractère nul : retiré
        line = _NUL_RE.sub(r"\1", line)
    return line


def parse_sample(text):
    if text is None:
        return None
    try:
        value = int(text.strip())
    except ValueError:
        raise Failure("Le paramètre « sample » est un nombre de lignes (1 à %d)." % SAMPLE_MAX_ROWS) from None
    if value < 1 or value > SAMPLE_MAX_ROWS:
        raise Failure("Le paramètre « sample » est un nombre de lignes (1 à %d)." % SAMPLE_MAX_ROWS)
    return value


def _clip(value, depth=0):
    """Valeur gardée dans l'échantillon : texte long coupé, géométrie lourde réduite (sa forme suffit)."""
    if isinstance(value, str):
        return value if len(value) <= SAMPLE_VALUE_CHARS else value[:SAMPLE_VALUE_CHARS] + "…"
    if isinstance(value, dict):
        if value.get("type") in GEOMETRY_TYPES and depth < 4:
            if len(json.dumps(value, separators=(",", ":"))) > 20000:
                if value["type"] == "GeometryCollection":
                    return {"type": "GeometryCollection", "geometries": [_clip(g, depth + 1) for g in (value.get("geometries") or [])[:5]]}
                return {"type": value["type"], "coordinates": _first_items(value.get("coordinates"), 3)}
            return value
        if depth > 8:
            return None
        return {k: _clip(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        if depth > 8:
            return None
        return [_clip(v, depth + 1) for v in value[:200]]
    return value


def _first_items(value, levels):
    if isinstance(value, list) and value and isinstance(value[0], list):
        return [_first_items(v, levels) for v in value[:20]]
    return value


def take_sample(rows, fmt, ctx, limit):
    """Les premières lignes, telles que lues (avant colonnes et conversions), bornées en nombre, octets et temps."""
    out = []
    size = 0
    fields = {}
    complete = True
    for _number, record in rows:
        if not isinstance(record, dict):
            continue
        clipped = _clip(record)
        text = json.dumps(clipped, ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=str)
        if out and size + len(text) > SAMPLE_OUTPUT_BYTES:
            complete = False
            break
        out.append(clipped)
        size += len(text)
        for key in record:
            fields.setdefault(key, None)
        if len(out) >= limit or ctx.late():
            complete = False
            break
    return out, list(fields), complete, size


def run():
    started = time.monotonic()
    fmt = (env("SOURCE_FORMAT") or "").strip().lower()
    if fmt not in FORMATS:
        raise Failure("Le paramètre « format » doit valoir %s (reçu : « %s »)." % (", ".join(FORMATS), fmt))
    sample = parse_sample(env("SOURCE_SAMPLE"))
    columns = parse_columns(env("SOURCE_COLUMNS"), fmt, sample is not None)
    root_text = env("SOURCE_ROOT")
    if root_text is not None and fmt not in ("json", "geojson"):
        log("« root » ignoré pour le format %s" % fmt)
        root_text = None
    options = parse_csv_options(env("SOURCE_CSV")) if fmt == "csv" else None
    if env("SOURCE_CSV") is not None and fmt != "csv":
        log("« csv » ignoré pour le format %s" % fmt)
    raw_options = env("SOURCE_OPTIONS")
    if raw_options is not None and fmt not in OPTION_FORMATS:
        log("« options » ignoré pour le format %s" % fmt)
        raw_options = None
    format_options = parse_reader_options(fmt, parse_json_param("options", raw_options) if raw_options is not None else None)
    load = env("SOURCE_LOAD")
    if load is not None and sample is not None:
        log("« load » ignoré pour un échantillon")
        load = None
    if load is not None:
        load = load.strip()
        if not RUN_ID_RE.match(load):
            raise Failure("Le paramètre « load » est l'identifiant de l'exécution ({{ execution.id }}).")
    # La base d'abord : un credential absent ou refusé se dit avant de lire la source
    pg = Pg() if load is not None else None

    src = open_source()
    problems = Problems()
    ctx = Context(problems, sample=sample is not None, deadline=started + SAMPLE_SECONDS if sample is not None else None)
    try:
        size = " (%s%s)" % (mib(src.size), ", gzip" if src.compressed else "") if src.size is not None else (" (gzip)" if src.compressed else "")
        what = "échantillon de %d ligne(s)" % sample if sample is not None else "%d colonne(s)" % len(columns)
        info("lecture de %s%s, format %s, %s%s" % (src.label, size, fmt, what, ", chargement en base" if pg else ""))
        if fmt == "csv":
            reader_options = {"csv": options, "columns": columns}
        elif fmt in ("json", "geojson", "jsonl"):
            reader_options = {"format": fmt, "root": root_text}
        else:
            reader_options = format_options
        rows = read_with(fmt, src, reader_options, ctx)
        counter = {"rows": 0, "bytes": 0}

        def lines():
            for number, row in convert_rows(rows, columns, fmt, problems):
                yield serialize(number, row, problems)
                counter["rows"] += 1
                if counter["rows"] % PROGRESS_EVERY == 0:
                    info("%d lignes lues (%.1f s)" % (counter["rows"], time.monotonic() - started))

        def chunks():
            parts = []
            size = 0
            for line in lines():
                data = line.encode("utf-8", "replace") + b"\n"
                parts.append(data)
                size += len(data)
                if size >= COPY_CHUNK:
                    counter["bytes"] += size
                    yield b"".join(parts)
                    parts, size = [], 0
            if parts:
                counter["bytes"] += size
                yield b"".join(parts)

        try:
            if sample is not None:
                try:
                    sampled, fields, complete, sampled_bytes = take_sample(rows, fmt, ctx, sample)
                finally:
                    rows.close()  # lecteur arrêté avant la fin : sa copie sur disque (archive) est retirée tout de suite
                counter["rows"] = len(sampled)
                counter["bytes"] = sampled_bytes
                result = {"sample": {"format": fmt, "rows": sampled, "fields": fields, "complete": complete, "details": ctx.details, "options": _public_options(fmt, format_options, ctx)}}
            elif pg:
                result = load_rows(pg, load, chunks())
            else:
                result = write_rows(lines(), counter)
        except UnicodeDecodeError as error:
            hint = " : précisez csv.encoding (par exemple windows-1252)" if fmt == "csv" else " : un fichier %s doit être en UTF-8" % fmt.upper()
            raise Failure("Le fichier n'est pas encodé en %s (octet illisible à la position %d)%s." % (options["encoding"] if fmt == "csv" else "UTF-8", error.start, hint)) from None
        except csv.Error as error:
            raise Failure("CSV illisible : %s." % error) from None
        except (gzip.BadGzipFile, EOFError, _zlib.error) as error:
            raise Failure("Fichier compressé illisible : %s." % error) from None
        except (urllib.error.URLError, socket.timeout, ConnectionError) as error:
            raise Failure("Lecture de la source interrompue : %s." % getattr(error, "reason", error)) from None
    finally:
        src.close()
        if pg:
            pg.close()

    found = describe_details(fmt, ctx.details)
    if found:
        info(found)
    peak = max_rss_bytes()
    if sample is not None:
        where = "rendue(s) dans l'échantillon"
    else:
        where = "chargée(s) dans _poad.source_rows" if pg else "écrite(s) dans %s" % OUTPUT_NAME
    info("%d ligne(s) %s (%s) en %.1f s%s" % (counter["rows"], where, mib(counter["bytes"]), time.monotonic() - started, ", mémoire max %s" % mib(peak) if peak else ""))
    if problems.count:
        detail = ", ".join("%s : %d" % (name, n) for name, n in sorted(problems.by_column.items()))
        log("%d problème(s) de conversion (%s)" % (problems.count, detail))
    return dict(result, rows=counter["rows"], problems={"count": problems.count, "examples": problems.examples})


def parse_reader_options(fmt, raw):
    if fmt not in OPTION_FORMATS:
        return {}
    return parse_options(fmt, raw)


def _public_options(fmt, options, ctx):
    """Les options telles qu'à écrire dans la déclaration (bloc origin.<format>) : ce qui a été lu, ou deviné."""
    if fmt in ("xlsx", "ods"):
        out = {}
        if ctx.details.get("sheet") is not None:
            out["sheet"] = ctx.details["sheet"]
        if options.get("header") is False:
            out["header"] = False
        elif ctx.details.get("header_row"):
            out["header"] = ctx.details["header_row"]
        return out
    if fmt == "xml":
        out = {}
        if ctx.details.get("records"):
            out["records"] = ctx.details["records"]
        if options.get("namespaces"):
            out["namespaces"] = options["namespaces"]
        return out
    if fmt == "ics" and options.get("expand"):
        expand = options["expand"]
        out = {"until": (expand["until"] - datetime.timedelta(days=1)).date().isoformat() if expand["until"].time() == datetime.time() else expand["until"].isoformat()}
        if expand.get("from") is not None:
            out["from"] = expand["from"].date().isoformat() if expand["from"].time() == datetime.time() else expand["from"].isoformat()
        return {"expand": out}
    if fmt == "gpx" and options.get("kinds") and tuple(options["kinds"]) != ("wpt", "rte", "trk"):
        return {"kinds": list(options["kinds"])}
    return {}


def describe_details(fmt, details):
    """Ce que le lecteur a trouvé, en une ligne de journal (jamais une valeur du fichier, sauf les noms de feuilles
    et de colonnes, qui sont la forme du fichier)."""
    if fmt in ("xlsx", "ods") and details.get("sheet") is not None:
        return "feuille « %s » (%d feuille(s) dans le classeur), en-tête ligne %s" % (details["sheet"], len(details.get("sheets") or []), details.get("header_row", "—"))
    if fmt == "xml" and details.get("records"):
        return "enregistrements « %s »" % details["records"]
    if fmt == "ics" and "events" in details:
        return "%d événement(s) VEVENT dans le calendrier" % details["events"]
    if fmt in ("kml", "kmz") and "placemarks" in details:
        return "%d Placemark(s)%s" % (details["placemarks"], " (document %s)" % details["document"] if details.get("document") else "")
    return None


def load_rows(pg, run_id, chunks):
    """Les lignes dans _poad.source_rows, d'un seul coup : la transaction échoue entière ou passe entière."""
    try:
        pg.execute("BEGIN")
        pg.execute("SET LOCAL poad.source_run = %s" % literal(run_id))
        # Une tentative précédente de la même exécution a pu laisser ses lignes
        pg.execute("DELETE FROM _poad.source_rows WHERE run_id = %s" % literal(run_id))
        pg.copy_in("COPY _poad.source_rows (doc) FROM STDIN WITH (FORMAT csv, QUOTE e'\\x01', DELIMITER e'\\x02')", chunks)
        pg.execute("COMMIT")
    except PgError as error:
        raise Failure("Chargement des lignes refusé par la base : %s." % error) from None
    return {"loaded": True}


def write_rows(lines, counter):
    out_dir = os.environ.get("POAD_FILES_OUT")
    deposit = not (out_dir and os.path.isdir(out_dir))
    if deposit:
        out_dir = os.environ.get("POAD_WORKDIR") or "/tmp"
    out_path = os.path.join(out_dir, OUTPUT_NAME)
    try:
        with open(out_path, "w", encoding="utf-8", newline="\n", buffering=1 << 20) as out:
            for line in lines:
                out.write(line)
                out.write("\n")
    except BaseException:
        _remove(out_path)
        raise
    size = os.path.getsize(out_path)
    counter["bytes"] = size
    if deposit:
        try:
            send_file(out_path, OUTPUT_NAME)
        except SendError as error:
            raise Failure("Le fichier %s n'a pas pu être déposé : %s." % (OUTPUT_NAME, error)) from None
    if size > LARGE_OUTPUT_BYTES:
        log("attention : %s fait %s, au-delà de la taille par défaut d'un fichier d'étape (50 Mo) : chargez plutôt en base (load)" % (OUTPUT_NAME, mib(size)))
    return {"file": OUTPUT_NAME}


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def main():
    try:
        result = run()
    except Failure as failure:
        report_failure(str(failure))
        return 1
    except MemoryError:
        report_failure("Mémoire insuffisante pour lire ce fichier : augmentez la mémoire de l'étape ou découpez la source.")
        return 1
    except SendError as error:
        log("poad-step: " + str(error))
        return 2
    try:
        send_output(result)
    except SendError as error:
        log("poad-step: " + str(error))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
