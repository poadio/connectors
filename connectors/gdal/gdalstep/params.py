# Paramètres de l'étape : lus dans leurs variables (GEO_*), validés un par un, jamais passés tels quels à un shell.
# Chaque valeur acceptée devient UN argument de la liste donnée à GDAL (subprocess, sans shell) ; une valeur qui
# pourrait être prise pour une option (« -… ») ou ouvrir une autre source de données (« /vsicurl/ », « PG: »…) est
# refusée ici, avant tout appel.

import math
import os
import re

from .step import Failure, env

OPERATIONS = ("convert", "raster", "info")

# Formats d'écriture vecteur : pilote GDAL, extensions acceptées (la première est ajoutée si le nom n'en a pas),
# plusieurs couches possibles dans un fichier, options de création.
VECTOR_FORMATS = {
    "gpkg": {"driver": "GPKG", "ext": (".gpkg",), "multi": True, "lco": []},
    "geojson": {"driver": "GeoJSON", "ext": (".geojson", ".json"), "multi": False, "lco": []},
    "shp_zip": {"driver": "ESRI Shapefile", "ext": (".shp.zip",), "multi": True, "lco": ["ENCODING=UTF-8"]},
    "fgb": {"driver": "FlatGeobuf", "ext": (".fgb",), "multi": False, "lco": []},
    "csv": {"driver": "CSV", "ext": (".csv",), "multi": False, "lco": ["GEOMETRY=AS_WKT"]},
    "kml": {"driver": "KML", "ext": (".kml",), "multi": True, "lco": []},
}
# GeoParquet : le pilote Parquet n'est pas dans l'image ubuntu-small (il demande libarrow, image ubuntu-full).
MISSING_FORMATS = {"geoparquet": "GeoParquet n'est pas disponible : le pilote Parquet n'est pas dans l'image GDAL ubuntu-small de ce connecteur."}

RASTER_FORMATS = {
    "gtiff": {"driver": "GTiff", "ext": (".tif", ".tiff")},
    "cog": {"driver": "COG", "ext": (".tif", ".tiff")},
}

# Pilotes de LECTURE permis (-if) : formats de fichiers qui ne renvoient vers aucune autre source. Exclus : VRT et
# OGR_VRT (renvoient vers n'importe quel fichier ou adresse), GML et GMLAS (schémas et xlink téléchargés), SQLite
# (fonctions VirtualOGR), WMS, WFS, OAPIF… (réseau), PostgreSQL (seulement par source_table, avec le credential).
VECTOR_INPUT_DRIVERS = ("ESRI Shapefile", "GPKG", "GeoJSON", "GeoJSONSeq", "FlatGeobuf", "CSV", "KML", "GPX", "MapInfo File", "OpenFileGDB", "DXF")
RASTER_INPUT_DRIVERS = ("GTiff", "PNG", "JPEG", "JP2OpenJPEG", "AAIGrid", "XYZ", "EHdr", "HFA", "GPKG")

GEOMETRY_TYPES = ("auto", "keep", "POINT", "MULTIPOINT", "LINESTRING", "MULTILINESTRING", "POLYGON", "MULTIPOLYGON", "GEOMETRY", "PROMOTE_TO_MULTI", "CONVERT_TO_LINEAR")
ENCODINGS = ("auto", "UTF-8", "CP1252", "ISO-8859-1", "ISO-8859-15")
MODES = ("create", "overwrite", "append")
RESAMPLINGS = ("near", "bilinear", "cubic", "cubicspline", "lanczos", "average", "mode", "min", "max", "med", "q1", "q3")
COMPRESSIONS = ("deflate", "lzw", "zstd", "none")
INFO_KINDS = ("auto", "vector", "raster")

# Schémas jamais lus ni écrits par l'étape (mêmes que PROTECTED_SCHEMAS de meta : services/meta/src/sql-import.ts)
PROTECTED_SCHEMAS = (
    "auth", "storage", "_poad", "_logs", "poad_migrations", "extensions", "pgsodium", "pgsodium_masks", "vault", "cron", "net",
    "graphql", "graphql_public", "realtime", "_realtime", "supabase_functions", "supabase_migrations", "pgbouncer", "pg_catalog",
    "information_schema", "pg_toast", "topology", "tiger", "tiger_data",
)

FILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")  # règle de l'exécuteur pour un fichier d'étape
IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
SRS_RE = re.compile(r"^(EPSG|IGNF|ESRI|OGC):([A-Za-z0-9_.]{1,40})$", re.I)
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_INPUT_MB = (1, 4096, 512)
MAX_SECONDS = (10, 3600, 1800)


def choice(name, var, options, default=None):
    value = env(var)
    if value is None:
        if default is None:
            raise Failure("Le paramètre « %s » est obligatoire (%s)." % (name, ", ".join(options)))
        return default
    value = value.strip()
    if value not in options:
        raise Failure("Le paramètre « %s » vaut « %s » : valeur inconnue (permises : %s)." % (name, short(value), ", ".join(options)))
    return value


def boolean(name, var, default=False):
    value = env(var)
    if value is None:
        return default
    text = value.strip().lower()
    if text in ("true", "1", "oui", "yes"):
        return True
    if text in ("false", "0", "non", "no"):
        return False
    raise Failure("Le paramètre « %s » est un booléen (true ou false), reçu « %s »." % (name, short(value)))


def integer(name, var, bounds):
    low, high, default = bounds
    value = env(var)
    if value is None:
        return default
    try:
        number = float(value.strip())
    except ValueError:
        raise Failure("Le paramètre « %s » est un nombre, reçu « %s »." % (name, short(value))) from None
    if not math.isfinite(number) or number != int(number) or not low <= number <= high:
        raise Failure("Le paramètre « %s » est un entier de %d à %d, reçu « %s »." % (name, low, high, short(value)))
    return int(number)


def short(text, size=80):
    text = CONTROL_RE.sub(" ", str(text))
    return text if len(text) <= size else text[:size] + "…"


def srs(name, var):
    """Système de coordonnées : seulement autorité:code (EPSG:2154, IGNF:LAMB93…). Ni WKT, ni chaîne PROJ (une chaîne
    PROJ peut nommer une grille, donc un fichier ou une adresse), ni chemin de fichier."""
    value = env(var)
    if value is None:
        return None
    m = SRS_RE.match(value.strip())
    if not m:
        raise Failure("Le paramètre « %s » est un code de système de coordonnées autorité:code (EPSG:2154, EPSG:4326, IGNF:LAMB93), reçu « %s »." % (name, short(value)))
    return m.group(1).upper() + ":" + m.group(2)


def numbers(name, var, count, example):
    value = env(var)
    if value is None:
        return None
    parts = [p.strip() for p in re.split(r"[,\s;]+", value.strip()) if p.strip()]
    try:
        out = [float(p) for p in parts]
    except ValueError:
        out = None
    if out is None or len(out) not in count or not all(math.isfinite(x) for x in out):
        raise Failure("Le paramètre « %s » attend %s nombres séparés par des virgules (%s), reçu « %s »." % (name, " ou ".join(str(c) for c in count), example, short(value)))
    return out


def bbox(name, var):
    box = numbers(name, var, (4,), "xmin,ymin,xmax,ymax")
    if box is not None and not (box[0] < box[2] and box[1] < box[3]):
        raise Failure("Le paramètre « %s » : xmin doit être inférieur à xmax et ymin à ymax (xmin,ymin,xmax,ymax)." % name)
    return box


def resolution(name, var):
    res = numbers(name, var, (1, 2), "10 ou 10,10")
    if res is None:
        return None
    if any(x <= 0 for x in res):
        raise Failure("Le paramètre « %s » : la résolution est positive." % name)
    return res if len(res) == 2 else [res[0], res[0]]


def plain_name(name, value, size=255):
    """Nom de couche ou de colonne : du texte, sans caractère de contrôle, qui ne commence pas par « - » (option) et
    n'ouvre aucune autre source."""
    value = value.strip()
    if not value or len(value) > size or CONTROL_RE.search(value) or value.startswith("-"):
        raise Failure("Le paramètre « %s » : nom refusé « %s » (texte de %d caractères au plus, sans caractère de contrôle, sans « - » au début)." % (name, short(value), size))
    if re.match(r"(?i)^(/vsi|pg:|[a-z][a-z0-9+.-]*://)", value):
        raise Failure("Le paramètre « %s » est un nom, pas une source de données : « %s »." % (name, short(value)))
    return value


def table(name, var, required=False):
    """schéma.table (ou table : schéma public), en minuscules ; jamais un schéma système."""
    value = env(var)
    if value is None:
        if required:
            raise Failure("Le paramètre « %s » est obligatoire (schéma.table, par exemple public.communes)." % name)
        return None
    parts = value.strip().split(".")
    if len(parts) == 1:
        parts = ["public"] + parts
    if len(parts) != 2 or not all(IDENT_RE.match(p) for p in parts):
        raise Failure("Le paramètre « %s » est schéma.table en minuscules, chiffres et _ (public.communes), reçu « %s »." % (name, short(value)))
    if parts[0] in PROTECTED_SCHEMAS or parts[0].startswith("pg_"):
        raise Failure("Le paramètre « %s » : le schéma « %s » est un schéma système de poad, ni lu ni écrit par une étape." % (name, parts[0]))
    return parts[0], parts[1]


def column_list(name, var):
    value = env(var)
    if value is None:
        return None
    cols = [c.strip() for c in value.split(",") if c.strip()]
    if not cols:
        return None
    if len(cols) > 500:
        raise Failure("Le paramètre « %s » : 500 colonnes au plus." % name)
    for c in cols:
        if '"' in c:
            raise Failure("Le paramètre « %s » : nom de colonne refusé « %s »." % (name, short(c)))
        plain_name(name, c, 128)
    return cols


# --- Filtre attributaire (where) ---------------------------------------------------------------------------------
#
# Une expression simple, vérifiée mot à mot : colonnes, nombres, textes entre apostrophes, comparaisons, AND / OR /
# NOT, IN, IS NULL, LIKE, ILIKE, BETWEEN, parenthèses. Ni appel de fonction, ni sous-requête, ni point-virgule, ni
# commentaire : avec une source PostGIS ou GeoPackage, GDAL passe ce texte tel quel à la base.

_WHERE_TOKEN = re.compile(
    r"\s+|'(?:[^']|'')*'|\"[^\"\x00-\x1f]{1,128}\"|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?"
    r"|[^\W\d][\w]*|<>|!=|<=|>=|[=<>+\-*/%,()]"
)
_WHERE_KEYWORDS = {"and", "or", "not", "in", "is", "null", "like", "ilike", "between", "true", "false"}
_WHERE_FORBIDDEN = {
    "select", "from", "union", "insert", "update", "delete", "drop", "create", "alter", "grant", "revoke", "copy", "execute",
    "exec", "into", "join", "with", "returning", "truncate", "attach", "pragma", "vacuum", "analyze", "call", "do", "set",
    "load_extension", "values", "table", "limit", "offset", "order", "group", "having", "case", "when", "then", "end", "cast",
}
MAX_WHERE = 2000


def where(name, var):
    value = env(var)
    if value is None:
        return None
    text = value.strip()
    if len(text) > MAX_WHERE:
        raise Failure("Le paramètre « %s » : %d caractères au plus." % (name, MAX_WHERE))
    if ";" in text or "--" in text or "/*" in text or "*/" in text:
        raise Failure("Le paramètre « %s » : ni point-virgule ni commentaire dans un filtre." % name)
    pos, depth, previous = 0, 0, None
    while pos < len(text):
        m = _WHERE_TOKEN.match(text, pos)
        if not m:
            raise Failure("Le paramètre « %s » : caractère refusé « %s » (position %d) ; un filtre se limite à des colonnes, nombres, 'textes', comparaisons, AND, OR, NOT, IN, IS NULL, LIKE, BETWEEN et parenthèses." % (name, text[pos], pos + 1))
        token = m.group(0)
        pos = m.end()
        if token.isspace():
            continue
        low = token.lower()
        if token == "(":
            if previous is not None and previous[0] == "ident":
                raise Failure("Le paramètre « %s » : appel de fonction refusé (« %s(…) ») ; un filtre compare des colonnes à des valeurs." % (name, previous[1]))
            depth += 1
        elif token == ")":
            depth -= 1
            if depth < 0:
                raise Failure("Le paramètre « %s » : parenthèse fermante en trop." % name)
        if re.match(r"[^\W\d]", token):
            if low in _WHERE_FORBIDDEN:
                raise Failure("Le paramètre « %s » : mot refusé « %s » ; un filtre n'est pas une requête." % (name, token))
            previous = ("keyword" if low in _WHERE_KEYWORDS else "ident", token)
        elif token.startswith('"'):
            previous = ("ident", token)
        else:
            previous = ("other", token)
    if depth != 0:
        raise Failure("Le paramètre « %s » : parenthèses non fermées." % name)
    return text


# --- Fichiers ----------------------------------------------------------------------------------------------------


def input_path(text):
    """Fichier d'une étape précédente : <étape>/<fichier> sous /files/in, sans en sortir."""
    base = os.environ.get("POAD_FILES_IN") or "/files/in"
    relative = text.strip()
    for prefix in (base.rstrip("/") + "/", "/files/in/"):
        if relative.startswith(prefix):
            relative = relative[len(prefix):]
    if not relative or relative.startswith("/") or "\\" in relative or "\0" in relative or ".." in relative.split("/"):
        raise Failure("Chemin de fichier refusé : « %s » (chemin relatif à /files/in : <étape>/<fichier>, sans « .. »)." % short(text))
    root = os.path.realpath(base)
    path = os.path.realpath(os.path.join(root, relative))
    if not path.startswith(root + os.sep):
        raise Failure("Chemin de fichier refusé : « %s »." % short(text))
    if not os.path.isfile(path):
        available = []
        for folder, _dirs, names in os.walk(root):
            for name in sorted(names):
                available.append(os.path.relpath(os.path.join(folder, name), root))
        hint = (" Fichiers reçus : %s." % ", ".join(sorted(available)[:20])) if available else " Aucun fichier reçu : l'étape qui le produit doit être placée avant celle-ci."
        raise Failure("Fichier introuvable : « %s »." % short(relative) + hint, "not_found")
    return path


def output_name(name, value, extensions, fallback):
    """Nom du fichier produit : règle de l'exécuteur (lettres, chiffres, . _ -), extension du format ajoutée si absente."""
    if value is None:
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", fallback).strip("._-") or "resultat"
        value = stem[:100] + extensions[0]
    value = value.strip()
    if not value.lower().endswith(tuple(extensions)):
        value += extensions[0]
    if not FILE_NAME_RE.match(value):
        raise Failure("Le paramètre « %s » : nom de fichier refusé « %s » (lettres, chiffres, « . », « _ » et « - », 120 caractères au plus, sans dossier)." % (name, short(value)))
    return value
