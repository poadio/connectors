#!/usr/bin/env python3
# Connecteur source-read : lit un fichier reçu d'une étape précédente (json,
# geojson, csv, jsonl), garde les colonnes déclarées, convertit chaque valeur
# (transform) et écrit une ligne JSON par ligne dans rows.jsonl.
#
# Monté en /poad/run.sh et lancé par « python3 -I -u /poad/run.sh » (voir
# fiche.json). Bibliothèque standard seulement : aucune dépendance installée.
#
# Lecture en flux : le CSV et le JSONL ligne à ligne, le JSON et le GeoJSON
# élément par élément du tableau de lignes (json.raw_decode sur un tampon
# glissant). La mémoire tient en un élément, pas en un fichier.
#
# Le résultat est rendu comme le fait lib/poad-step.sh (même contrat HTTP) :
#   POST $POAD_STEP_URL/result   { "output": … } ou { "error": { "message": … } }
# rows.jsonl est écrit dans $POAD_FILES_OUT (relevé par l'exécuteur à la fin de
# l'étape) ; sans ce dossier, il est déposé par PUT $POAD_STEP_URL/files/rows.jsonl.
#
# Journal : avancement sur stdout (info), avertissements et erreurs sur stderr (warn). Jamais de valeur lue
# dans le fichier, jamais de jeton.

import csv
import datetime
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request

OUTPUT_NAME = "rows.jsonl"
MAX_EXAMPLES = 20  # exemples de problèmes rendus dans le résultat
PREVIEW_CHARS = 80  # longueur d'une valeur citée dans un exemple
CHUNK_CHARS = 1 << 20  # lecture du JSON par blocs d'un million de caractères
MAX_ELEMENT_CHARS = 32 << 20  # une ligne JSON (élément du tableau) plus grosse est refusée (mémoire de l'étape)
CSV_FIELD_LIMIT = 64 << 20  # un champ CSV peut porter une géométrie (WKT…)
LARGE_OUTPUT_BYTES = 50 << 20  # au-delà, le fichier dépasse la taille par défaut d'un fichier d'étape
PROGRESS_EVERY = 50000

FORMATS = ("json", "geojson", "csv", "jsonl")
TRANSFORMS = ("text", "trim", "number", "integer", "boolean", "date", "geojson", "json")
COLUMN_KEYS = ("from", "transform")
CSV_KEYS = ("delimiter", "header", "encoding", "quote")
GEOMETRY_TYPES = ("Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon", "GeometryCollection")
FEATURE_MEMBERS = ("id", "type", "bbox")  # membres de la Feature, lus si la propriété du même nom manque


def log(message):
    """Avertissement ou erreur : stderr (niveau warn au puits de logs)."""
    print(message, file=sys.stderr, flush=True)


def info(message):
    """Avancement : stdout (niveau info au puits de logs)."""
    print(message, file=sys.stdout, flush=True)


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


class Failure(Exception):
    """Échec de l'étape : message en français, rendu à poad tel quel."""


def report_failure(message):
    log("erreur : " + message)
    try:
        body = json.dumps({"error": {"message": message}}, ensure_ascii=False).encode("utf-8")
        _send("POST", "/result", body, "application/json")
    except SendError as error:
        log("poad-step: " + str(error))
        log("poad-step: l'erreur n'a pas pu être transmise à poad")


# ---------------------------------------------------------------------------
# Chemins « from » : nom, a.b, centre.coordinates[0], ["clé.avec.point"]

_INDEX_RE = re.compile(r'\[(-?\d+)\]|\["((?:[^"\\]|\\.)*)"\]')
_NAME_RE = re.compile(r"[^.\[\]]+")


def parse_path(text):
    """« a.b[0] » → ["a", "b", 0]. Lève ValueError si le chemin est mal formé."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("chemin vide")
    text = text.strip()
    out = []
    i = 0
    while i < len(text):
        match = _INDEX_RE.match(text, i) if text[i] == "[" else _NAME_RE.match(text, i)
        if not match:
            raise ValueError("chemin mal formé : « %s »" % text)
        if text[i] == "[":
            index, quoted = match.groups()
            out.append(int(index) if index is not None else json.loads('"' + quoted + '"'))
        else:
            out.append(match.group(0))
        i = match.end()
        if i < len(text):
            if text[i] == ".":
                i += 1
                if i == len(text) or text[i] in ".[":
                    raise ValueError("chemin mal formé : « %s »" % text)
            elif text[i] != "[":
                raise ValueError("chemin mal formé : « %s »" % text)
    return out


MISSING = object()


def resolve(value, path):
    for segment in path:
        if isinstance(value, dict):
            if isinstance(segment, int):
                segment = str(segment)
            if segment not in value:
                return MISSING
            value = value[segment]
        elif isinstance(value, list):
            if isinstance(segment, str):
                if not re.fullmatch(r"-?\d+", segment):
                    return MISSING
                segment = int(segment)
            if segment >= len(value) or segment < -len(value):
                return MISSING
            value = value[segment]
        else:
            return MISSING
    return value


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


def parse_columns(text, fmt):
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
# Lecture JSON en flux : les éléments d'un tableau, un par un


class JsonStream:
    """Parcourt un document JSON jusqu'au tableau désigné par `path` et rend ses éléments un par un."""

    _WS = re.compile(r"[ \t\r\n]*")

    def __init__(self, handle):
        self.handle = handle
        self.buf = ""
        self.pos = 0
        self.eof = False
        self.decoder = json.JSONDecoder(parse_constant=lambda _name: None)

    def _fill(self, size=CHUNK_CHARS):
        if self.eof:
            return False
        chunk = self.handle.read(size)
        if not chunk:
            self.eof = True
            return False
        self.buf = self.buf[self.pos:] + chunk
        self.pos = 0
        return True

    def offset_hint(self):
        return "vers le caractère %d du bloc lu" % self.pos

    def peek(self):
        while True:
            self.pos = self._WS.match(self.buf, self.pos).end()
            if self.pos < len(self.buf):
                return self.buf[self.pos]
            if not self._fill():
                return ""

    def expect(self, char, what):
        if self.peek() != char:
            found = self.peek()
            raise Failure("JSON illisible : %s attendu, trouvé %s." % (what, "« %s »" % found if found else "la fin du fichier"))
        self.pos += 1

    def value(self):
        """Décode la valeur qui commence à la position courante (après peek)."""
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buf, self.pos)
            except ValueError as error:
                if self.eof:
                    raise Failure("JSON illisible : %s." % error.msg) from None
                if len(self.buf) - self.pos > MAX_ELEMENT_CHARS:
                    raise Failure("JSON illisible, ou un élément de plus de %d Mio : %s." % (MAX_ELEMENT_CHARS >> 20, error.msg)) from None
                # Élément coupé par la fin du bloc : lire davantage (au moins autant que déjà en main)
                self._fill(max(CHUNK_CHARS, len(self.buf) - self.pos))
                continue
            # Un nombre peut finir pile sur la fin du bloc et continuer dans le suivant
            if end == len(self.buf) and not self.eof and self._fill():
                continue
            self.pos = end
            return value

    def seek_array(self, path, label):
        """Avance jusqu'au tableau désigné par `path` (liste de clés et d'indices)."""
        walked = []
        for segment in path:
            char = self.peek()
            if char == "{" and isinstance(segment, str):
                self.pos += 1
                found = False
                if self.peek() == "}":
                    self.pos += 1
                else:
                    while True:
                        if self.peek() != '"':
                            raise Failure("JSON illisible : nom de clé attendu.")
                        key = self.value()
                        self.expect(":", "« : »")
                        self.peek()
                        if key == segment:
                            found = True
                            break
                        self.value()  # valeur voisine, sans intérêt
                        sep = self.peek()
                        self.pos += 1
                        if sep == "}":
                            break
                        if sep != ",":
                            raise Failure("JSON illisible : « , » ou « } » attendu.")
                if not found:
                    raise Failure("root introuvable : pas de clé « %s » dans %s." % (segment, ".".join(map(str, walked)) or "la racine"))
            elif char == "[" and isinstance(segment, int) and segment >= 0:
                self.pos += 1
                index = 0
                while True:
                    if self.peek() == "]":
                        raise Failure("root introuvable : pas d'élément %d dans %s." % (segment, ".".join(map(str, walked)) or "la racine"))
                    if index == segment:
                        break
                    self.value()
                    sep = self.peek()
                    self.pos += 1
                    if sep != ",":
                        raise Failure("root introuvable : pas d'élément %d dans %s." % (segment, ".".join(map(str, walked)) or "la racine"))
                    index += 1
            elif char == "":
                raise Failure("JSON illisible : fichier vide ou tronqué.")
            else:
                raise Failure("root introuvable : « %s » n'existe pas dans %s." % (label, ".".join(map(str, walked)) or "la racine"))
            walked.append(segment)
        char = self.peek()
        if char != "[":
            if not path:
                kind = "un objet" if char == "{" else ("vide" if char == "" else "une valeur simple")
                raise Failure("La racine du fichier n'est pas un tableau (c'est %s) : précisez « root », le chemin du tableau de lignes (par exemple data.items)." % kind)
            raise Failure("root « %s » ne désigne pas un tableau." % label)
        self.pos += 1

    def elements(self):
        if self.peek() == "]":
            self.pos += 1
            return
        while True:
            if self.peek() == "":
                raise Failure("JSON illisible : fichier tronqué dans le tableau de lignes.")
            yield self.value()
            sep = self.peek()
            self.pos += 1
            if sep == "]":
                return
            if sep != ",":
                raise Failure("JSON illisible : « , » ou « ] » attendu après une ligne%s." % ("" if sep else " (fichier tronqué)"))


def first_char(path, encoding):
    with open(path, "r", encoding=encoding) as handle:
        while True:
            char = handle.read(1)
            if char == "" or not char.isspace():
                return char


def read_json(path, fmt, root_text):
    if root_text is not None:
        try:
            root = parse_path(root_text)
        except ValueError as error:
            raise Failure("Le paramètre « root » : %s." % error) from None
        label = root_text.strip()
    elif fmt == "geojson" and first_char(path, "utf-8-sig") != "[":
        root, label = ["features"], "features"
    else:
        root, label = [], ""
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        stream = JsonStream(handle)
        stream.seek_array(root, label)
        yield from enumerate(stream.elements(), 1)


def read_jsonl(path, problems):
    with open(path, "r", encoding="utf-8-sig", newline=None) as handle:
        decoder = json.JSONDecoder(parse_constant=lambda _name: None)
        seen = 0
        good = 0
        for number, line in enumerate(handle, 1):
            text = line.strip()
            if not text:
                continue
            seen += 1
            try:
                value = decoder.decode(text)
            except ValueError as error:
                problems.add(number, None, text, "ligne JSON illisible (%s), ignorée" % error.msg)
                if good == 0 and seen >= 1000:
                    raise Failure("Fichier JSONL illisible : aucune des 1000 premières lignes n'est du JSON.") from None
                continue
            good += 1
            yield number, value
        if seen and not good:
            raise Failure("Fichier JSONL illisible : aucune ligne n'est du JSON.")


def sniff_delimiter(path, encoding):
    """Le séparateur qui découpe les premières lignes en un même nombre de champs (au moins 2) ; « , » sinon."""
    with open(path, "r", encoding=encoding, newline="") as handle:
        sample = handle.read(1 << 16)
    lines = sample.splitlines()
    if len(sample) == 1 << 16 and len(lines) > 1:
        lines = lines[:-1]  # dernière ligne peut-être coupée
    lines = [line for line in lines[:50] if line.strip()]
    best, best_fields = ",", 1
    for delimiter in (",", ";", "\t", "|"):
        try:
            counts = {len(record) for record in csv.reader(lines, delimiter=delimiter)}
        except csv.Error:
            continue
        if len(counts) == 1:
            fields = counts.pop()
            if fields > best_fields:
                best, best_fields = delimiter, fields
    return best


def read_csv(path, options, columns):
    encoding = options["encoding"]
    if encoding.lower().replace("_", "-") in ("utf-8", "utf8"):
        encoding = "utf-8-sig"  # BOM éventuel retiré
    delimiter = options["delimiter"]
    if delimiter is None:
        delimiter = sniff_delimiter(path, encoding)
        if delimiter != ",":
            info("séparateur CSV détecté : %s" % ("tabulation" if delimiter == "\t" else "« %s »" % delimiter))
    csv.field_size_limit(CSV_FIELD_LIMIT)
    with open(path, "r", encoding=encoding, newline="") as handle:
        reader = csv.reader(handle, delimiter=delimiter, quotechar=options["quote"], strict=False)
        if options["header"]:
            header = None
            for record in reader:
                if record:
                    header = record
                    break
            if header is None:
                return
            names = {}
            for index, name in enumerate(header):
                names.setdefault(name, index)
                names.setdefault(name.strip(), index)
            for column in columns:
                source = column.source
                if isinstance(source, int):
                    column.csv_index = source
                elif source in names:
                    column.csv_index = names[source]
                elif source.strip() in names:
                    column.csv_index = names[source.strip()]
                elif re.fullmatch(r"\d+", source.strip()):
                    column.csv_index = int(source.strip())
                else:
                    shown = ", ".join("« %s »" % h for h in header[:30])
                    raise Failure("Colonne CSV introuvable : « %s » (pour « %s »). En-tête : %s." % (source, column.name, shown))
        else:
            for column in columns:
                source = column.source
                if isinstance(source, int) or re.fullmatch(r"\d+", str(source).strip()):
                    column.csv_index = int(source)
                else:
                    raise Failure("La colonne « %s » : sans en-tête (csv.header false), « from » est un numéro de colonne (0 pour la première)." % column.name)
        number = 0
        for record in reader:
            if record:
                number += 1
                yield number, record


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


def run():
    started = time.monotonic()
    fmt = (env("SOURCE_FORMAT") or "").strip().lower()
    if fmt not in FORMATS:
        raise Failure("Le paramètre « format » doit valoir %s (reçu : « %s »)." % (", ".join(FORMATS), fmt))
    columns = parse_columns(env("SOURCE_COLUMNS"), fmt)
    root_text = env("SOURCE_ROOT")
    if root_text is not None and fmt in ("csv", "jsonl"):
        log("« root » ignoré pour le format %s" % fmt)
        root_text = None
    options = parse_csv_options(env("SOURCE_CSV")) if fmt == "csv" else None
    if env("SOURCE_CSV") is not None and fmt != "csv":
        log("« csv » ignoré pour le format %s" % fmt)
    path = input_path(env("SOURCE_INPUT"))
    info("lecture de %s (%s, %s), %d colonne(s)" % (os.path.relpath(path, os.path.realpath(os.environ.get("POAD_FILES_IN") or "/files/in")), fmt, mib(os.path.getsize(path)), len(columns)))

    problems = Problems()
    if fmt == "csv":
        source = read_csv(path, options, columns)
    elif fmt == "jsonl":
        source = read_jsonl(path, problems)
    else:
        source = read_json(path, fmt, root_text)

    out_dir = os.environ.get("POAD_FILES_OUT")
    deposit = not (out_dir and os.path.isdir(out_dir))
    if deposit:
        out_dir = os.environ.get("POAD_WORKDIR") or "/tmp"
    out_path = os.path.join(out_dir, OUTPUT_NAME)

    count = 0
    try:
        with open(out_path, "w", encoding="utf-8", newline="\n", buffering=1 << 20) as out:
            for number, row in convert_rows(source, columns, fmt, problems):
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
                out.write(line)
                out.write("\n")
                count += 1
                if count % PROGRESS_EVERY == 0:
                    info("%d lignes lues (%.1f s)" % (count, time.monotonic() - started))
    except UnicodeDecodeError as error:
        _remove(out_path)
        hint = " : précisez csv.encoding (par exemple windows-1252)" if fmt == "csv" else " : un fichier JSON doit être en UTF-8"
        raise Failure("Le fichier n'est pas encodé en %s (octet illisible à la position %d)%s." % (options["encoding"] if fmt == "csv" else "UTF-8", error.start, hint)) from None
    except csv.Error as error:
        _remove(out_path)
        raise Failure("CSV illisible : %s." % error) from None
    except Failure:
        _remove(out_path)
        raise

    size = os.path.getsize(out_path)
    if deposit:
        try:
            send_file(out_path, OUTPUT_NAME)
        except SendError as error:
            raise Failure("Le fichier %s n'a pas pu être déposé : %s." % (OUTPUT_NAME, error)) from None
    if size > LARGE_OUTPUT_BYTES:
        log("attention : %s fait %s, au-delà de la taille par défaut d'un fichier d'étape (50 Mo)" % (OUTPUT_NAME, mib(size)))

    peak = max_rss_bytes()
    info("%d ligne(s) écrite(s) dans %s (%s) en %.1f s%s" % (count, OUTPUT_NAME, mib(size), time.monotonic() - started, ", mémoire max %s" % mib(peak) if peak else ""))
    if problems.count:
        detail = ", ".join("%s : %d" % (name, n) for name, n in sorted(problems.by_column.items()))
        log("%d problème(s) de conversion (%s)" % (problems.count, detail))
    return {"rows": count, "file": OUTPUT_NAME, "problems": {"count": problems.count, "examples": problems.examples}}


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
