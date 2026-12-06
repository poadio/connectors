# Lancement des outils GDAL : liste d'arguments (jamais de shell), environnement reconstruit, réseau coupé, bornes.
#
# Environnement : rien n'est hérité de l'étape sauf PATH, LD_PRELOAD (tcmalloc de l'image) et, seulement quand l'outil
# parle à la base du projet, les variables PG* du credential (PGPASSWORD reste une variable : jamais dans la ligne de
# commande, jamais au journal ; la source « PG: » est vide, libpq lit ses variables). Une variable GDAL_* ou CPL_*
# posée ailleurs n'atteint donc jamais GDAL.
#
# Réseau : GDAL ne télécharge rien. /vsicurl/ et ses cousins n'acceptent aucune extension
# (CPL_VSIL_CURL_ALLOWED_EXTENSIONS), toute requête HTTP de GDAL part vers un mandataire qui n'existe pas
# (127.0.0.1:9), PROJ_NETWORK=OFF (pas de grille téléchargée), les pilotes réseau et ceux qui renvoient vers
# d'autres sources sont écartés (GDAL_SKIP), la lecture se limite aux pilotes de fichiers permis (-if).
#
# Bornes : délai (le groupe de processus est tué au-delà), taille d'un fichier écrit (RLIMIT_FSIZE : GDAL s'arrête au
# lieu de remplir le disque), cache raster, nombre de fils.
#
# Journal : chaque ligne de GDAL (stderr : Warning, ERROR ; stdout : avancement) est relayée, masquée, au puits de
# logs ; au-delà de MAX_RELAYED lignes, seules les erreurs passent encore, et le reste est compté.

import os
import resource
import signal
import subprocess
import threading
import time

from .step import Failure, GdalFailure, info, mask, warn

MAX_RELAYED = 300
LIMIT_SECONDS = [0]  # max_seconds de l'étape, pour les messages
MAX_EXAMPLES = 20
MAX_CAPTURE = 64 << 20  # sortie JSON d'ogrinfo / gdalinfo gardée en mémoire

DEAD_PROXY = "http://127.0.0.1:9"
# Pilotes écartés (tous présents dans l'image 3.13.3 : un nom absent ferait un avertissement à chaque appel). Réseau,
# renvoi vers d'autres sources ou programmes externes : VRT, OGR_VRT, GTI, GDALG, STACIT, Zarr (références kerchunk),
# GPSBabel (lance un programme), WMS, WFS, OAPIF… ; et ce que l'étape ne lit pas (SQLite et ses VirtualOGR, GML).
SKIPPED_DRIVERS = (
    "VRT", "OGR_VRT", "GTI", "GDALG", "DERIVED", "WMS", "WMTS", "WCS", "WFS", "OAPIF", "OGCAPI", "STACIT", "STACTA", "EEDA",
    "EEDAI", "ESRIC", "NGW", "Elasticsearch", "PLSCENES", "DAAS", "PLMOSAIC", "GMLAS", "GML", "SQLite", "MBTiles", "CSW",
    "Carto", "AmigoCloud", "OGR_PDS", "ADBC", "XLS", "HTTP", "VICAR", "ODS", "XLSX", "SXF", "OSM", "NAS", "PostGISRaster",
    "GPSBabel", "KMLSUPEROVERLAY", "PDF", "PMTiles", "Zarr", "MRF", "VFK", "GTFS",
)


def hardened_env(with_pg=False):
    out = {
        "PATH": os.environ.get("PATH") or "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": os.environ.get("POAD_WORKDIR") or "/work",
        # Réseau de GDAL coupé
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".poad-reseau-interdit",
        "GDAL_HTTP_PROXY": DEAD_PROXY,
        "GDAL_HTTPS_PROXY": DEAD_PROXY,
        "HTTP_PROXY": DEAD_PROXY,
        "HTTPS_PROXY": DEAD_PROXY,
        "http_proxy": DEAD_PROXY,
        "https_proxy": DEAD_PROXY,
        "ALL_PROXY": DEAD_PROXY,
        "GDAL_HTTP_TIMEOUT": "1",
        "GDAL_HTTP_CONNECTTIMEOUT": "1",
        "GDAL_HTTP_MAX_RETRY": "0",
        "PROJ_NETWORK": "OFF",
        "GDAL_SKIP": " ".join(SKIPPED_DRIVERS),
        "GML_DOWNLOAD_WFS_SCHEMA": "NO",
        "GML_SKIP_RESOLVE_ELEMS": "ALL",
        # Pas de fichiers annexes .aux.xml (lus ou écrits) à côté des sources
        "GDAL_PAM_ENABLED": "NO",
        # Ressources
        "GDAL_CACHEMAX": "256",
        "GDAL_NUM_THREADS": "2",
        "OGR_SQLITE_JOURNAL": "OFF",
        "CPL_TMPDIR": os.environ.get("GEO_TMPDIR") or "/tmp",
    }
    if os.environ.get("LD_PRELOAD"):
        out["LD_PRELOAD"] = os.environ["LD_PRELOAD"]
    if with_pg:
        for name in ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD", "PGSSLMODE"):
            if os.environ.get(name):
                out[name] = os.environ[name]
        out["PGAPPNAME"] = "poad-gdal"
        out["PGCONNECT_TIMEOUT"] = "30"
        out["PG_USE_COPY"] = "YES"
        out["PG_LIST_ALL_TABLES"] = "NO"
        # Pas de schéma ogr_system_tables ni de déclencheur d'événement créés dans la base du projet
        out["OGR_PG_ENABLE_METADATA"] = "NO"
    return out


class Messages:
    """Avertissements et erreurs de GDAL, comptés ; quelques exemples gardés pour le résultat et les messages."""

    def __init__(self):
        self.warnings = 0
        self.errors = []
        self.examples = []
        self.relayed = 0
        self.dropped = 0
        self.lock = threading.Lock()

    def add(self, line, tool):
        text = mask(line.strip())
        if not text:
            return
        is_error = text.startswith(("ERROR", "FAILURE"))
        with self.lock:
            if is_error:
                self.errors.append(text)
                self.errors = self.errors[-10:]
            elif text.startswith("Warning"):
                self.warnings += 1
                if len(self.examples) < MAX_EXAMPLES and text not in self.examples:
                    self.examples.append(text[:300])
            if self.relayed < MAX_RELAYED or is_error:
                self.relayed += 1
                warn("%s: %s" % (tool, text))
            else:
                self.dropped += 1

    def summary(self):
        return {"count": self.warnings, "examples": list(self.examples)}


def _limits(fsize):
    def apply():
        os.setsid()
        if fsize:
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


def describe(argv):
    """La commande telle qu'on peut l'écrire au journal : chemins et noms seulement (aucun secret n'est jamais un
    argument : PG: est vide, les adresses sont déjà des fichiers locaux)."""
    return mask(" ".join(a if a and all(c.isalnum() or c in "/._:-=,+@" for c in a) else "'" + a.replace("'", "'\\''") + "'" for a in argv))


def run(argv, deadline, messages, with_pg=False, capture=False, fsize=None, quiet=False):
    """Lance un outil GDAL ; rend sa sortie standard (capture=True) ou None. Failure si le délai est dépassé ou si
    l'outil échoue (avec ses dernières erreurs)."""
    tool = os.path.basename(argv[0])
    left = deadline - time.monotonic()
    if left <= 0:
        raise Failure("Délai dépassé (max_seconds) avant %s : arrêt." % tool)
    if not quiet:
        info("%s : %s" % (tool, describe(argv[1:])))
    started = time.monotonic()
    messages.errors = []
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=hardened_env(with_pg), preexec_fn=_limits(fsize), close_fds=True,
        )
    except OSError as error:
        raise Failure("%s introuvable dans l'image : %s." % (tool, error)) from None
    captured = bytearray()
    overflow = [False]

    def read_err():
        for raw in iter(proc.stderr.readline, b""):
            messages.add(raw.decode("utf-8", "replace"), tool)

    def read_out():
        if capture:
            while True:
                chunk = proc.stdout.read(1 << 16)
                if not chunk:
                    break
                if len(captured) + len(chunk) > MAX_CAPTURE:
                    overflow[0] = True
                    continue
                captured.extend(chunk)
        else:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    messages.add(line, tool) if line.startswith(("Warning", "ERROR")) else info("%s: %s" % (tool, mask(line)))

    threads = [threading.Thread(target=read_err, daemon=True), threading.Thread(target=read_out, daemon=True)]
    for t in threads:
        t.start()
    timed_out = False
    try:
        proc.wait(timeout=max(1.0, left))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
    for t in threads:
        t.join(timeout=5)
    elapsed = time.monotonic() - started
    if timed_out:
        raise Failure("Délai dépassé (max_seconds = %d s) : %s arrêté (il tournait depuis %.0f s) ; fichiers temporaires supprimés (vers une table, la transaction est annulée : la table reste telle qu'avant)." % (LIMIT_SECONDS[0], tool, elapsed))
    code = proc.returncode
    if code == -signal.SIGXFSZ or code == 128 + signal.SIGXFSZ:
        raise Failure("%s arrêté : un fichier écrit dépasse la place permise (%d Mio)." % (tool, (fsize or 0) >> 20))
    if code != 0:
        last = "; ".join(e[:400] for e in messages.errors[-3:]) or "code de sortie %d" % code
        raise GdalFailure("%s a échoué : %s" % (tool, last))
    if overflow[0]:
        raise Failure("%s : sortie trop longue (plus de %d Mio)." % (tool, MAX_CAPTURE >> 20))
    if not quiet:
        info("%s terminé en %.1f s" % (tool, elapsed))
    return bytes(captured) if capture else None
