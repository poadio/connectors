# Archives : un ZIP est lu par GDAL en place (/vsizip/), un fichier gzip par /vsigzip/. Avant de le passer à GDAL,
# le ZIP est inspecté ici (répertoire central seulement, rien n'est décompressé) : nombre d'entrées, taille
# décompressée annoncée, taux de compression, entrées chiffrées, chemins. Le fichier à lire dans l'archive est
# choisi ici (inner_path, ou le seul jeu de données qu'elle contient).

import os
import re
import zipfile

from . import errors
from .step import Failure
from .params import short

MAX_ENTRIES = 10000
MAX_TOTAL = 4 << 30  # 4 Gio décompressés en tout
MAX_RATIO = 200  # au-delà : bombe de décompression probable

# Extensions d'un jeu de données (le premier fichier à ouvrir) ; les fichiers annexes (.dbf, .shx, .prj, .cpg…) non
VECTOR_EXT = (".shp", ".gpkg", ".geojson", ".json", ".geojsonl", ".geojsons", ".fgb", ".csv", ".kml", ".gpx", ".tab", ".mif", ".dxf")
RASTER_EXT = (".tif", ".tiff", ".png", ".jpg", ".jpeg", ".jp2", ".asc", ".xyz", ".img", ".bil", ".gpkg")


def magic(path):
    with open(path, "rb") as handle:
        head = handle.read(4)
    if head[:4] == b"PK\x03\x04" or head[:4] == b"PK\x05\x06":
        return "zip"
    if head[:2] == b"\x1f\x8b":
        return "gzip"
    return None


def check_zip(path):
    """Répertoire central lu et jugé ; rend la liste des noms de fichiers. Failure si l'archive est piégée."""
    shown = errors.strip_paths(path)
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as error:
        raise Failure("Archive illisible : « %s » n'est pas une archive ZIP valide (fichier abîmé, incomplet, ou d'un autre format renommé)." % shown, "archive", "zipfile : %s : %s" % (path, error)) from None
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise Failure("Archive refusée : %d entrées, %d au plus." % (len(infos), MAX_ENTRIES), "archive")
        total = 0
        names = []
        for item in infos:
            if item.flag_bits & 0x1:
                raise Failure("Archive refusée : l'entrée « %s » est chiffrée." % short(item.filename), "archive")
            total += item.file_size
            if item.compress_size and item.file_size / item.compress_size > MAX_RATIO and item.file_size > (1 << 20):
                raise Failure("Archive refusée : l'entrée « %s » se décompresse %d fois (bombe de décompression probable, %d au plus)." % (short(item.filename), item.file_size // item.compress_size, MAX_RATIO), "archive")
            if not item.is_dir():
                names.append(item.filename)
        if total > MAX_TOTAL:
            raise Failure("Archive refusée : %d Mio décompressés, %d Mio au plus." % (total >> 20, MAX_TOTAL >> 20), "archive")
    if not names:
        raise Failure("Archive vide : « %s » ne contient aucun fichier." % shown, "archive")
    return names


def _unsafe(inner):
    """Chemin d'entrée inutilisable pour /vsizip/ : vide, absolu, « . » / « .. », barre oblique inverse, contrôle."""
    parts = inner.split("/")
    return not inner or "\\" in inner or "\0" in inner or any(p in ("", ".", "..") for p in parts) or re.search(r"[\x00-\x1f]", inner)


def _safe_inner(text):
    inner = text.strip().strip("/")
    if _unsafe(inner):
        raise Failure("Le paramètre « inner_path » : chemin refusé « %s » (chemin relatif dans l'archive, sans « .. »)." % short(text))
    return inner


def pick(names, inner, kind):
    """Le chemin, dans l'archive, du jeu de données à ouvrir."""
    if inner is not None:
        inner = _safe_inner(inner)
        if inner not in names and not any(n.startswith(inner + "/") for n in names):
            raise Failure("« %s » n'est pas dans l'archive. Contenu : %s." % (short(inner), listing(names)), "not_found")
        return inner
    # Choix automatique : seules les entrées de chemin sûr (un nom « ../x.shp », « /x.csv » ou « a\\b.shp » de
    # l'archive n'est jamais passé à /vsizip/)
    names = [n for n in names if n == n.strip() and not n.startswith("/") and not _unsafe(n)]
    exts = RASTER_EXT if kind == "raster" else VECTOR_EXT
    found = [n for n in names if n.lower().endswith(exts) and not os.path.basename(n).startswith(("._", "."))]
    gdb = sorted({n.split(".gdb/")[0] + ".gdb" for n in names if ".gdb/" in n})
    candidates = found + gdb
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise Failure("Aucune couche lisible : l'archive ne contient aucun jeu de données reconnu (%s). Contenu : %s." % (", ".join(exts), listing(names)), "no_layer")
    raise Failure("L'archive contient plusieurs jeux de données : précisez « inner_path » parmi %s." % listing(candidates))


def listing(names, limit=20):
    shown = ", ".join(short(n, 120) for n in names[:limit])
    return shown + (" … (%d en tout)" % len(names) if len(names) > limit else "")


def gdal_path(path, kind, inner):
    """Chemin à donner à GDAL pour le fichier local `path` (déjà sous le dossier de travail ou /files/in).
    Rend (chemin GDAL, description pour le journal)."""
    nature = magic(path)
    if nature == "zip":
        if not path.lower().endswith(".zip"):
            raise Failure("interne : archive ZIP sans extension .zip")
        names = check_zip(path)
        chosen = pick(names, inner, kind)
        return "/vsizip/" + path + "/" + chosen, "ZIP, " + chosen
    if inner is not None:
        raise Failure("Le paramètre « inner_path » ne sert qu'avec une archive ZIP.")
    if nature == "gzip":
        return "/vsigzip/" + path, "gzip"
    return path, None
