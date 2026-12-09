# Contrat d'exécution d'une étape (même contrat que lib/poad-step.sh et source-read) :
#   POST $POAD_STEP_URL/result   { "output": … } ou { "error": { "message": … } }
#   fichiers produits : dans $POAD_FILES_OUT (relevés par l'exécuteur), sinon PUT $POAD_STEP_URL/files/<nom>.
#
# Journal : une ligne par événement ; avancement sur stdout (info au puits de logs), avertissements et erreurs sur
# stderr (warn). L'exécuteur relaie les deux au puits avec flow, run_id et step. Rien de secret n'y est écrit :
# chaque ligne passe par mask().

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request


class Failure(Exception):
    """Échec attendu : son message, lisible, est rendu à poad avec un code stable (errors.CODES). `detail` : le message
    brut de GDAL d'où il vient, pour la ligne debug du développeur."""

    def __init__(self, message, code=None, detail=None):
        super().__init__(message)
        self.code = code
        self.detail = detail


class GdalFailure(Failure):
    """Échec d'un outil GDAL : son message est le message BRUT (« ogr2ogr a échoué : ERROR 4: `/work/…' … »), que
    run.py peut encore tester ; il est expliqué (errors.explain) seulement au moment d'être rendu."""

    def __init__(self, raw):
        super().__init__(raw, None, raw)


# Ce qui ne doit jamais sortir de l'étape, même recopié par GDAL ou par une erreur : mêmes familles que
# engine/scripts/mask-secrets.sed (mot de passe, jeton, en-tête d'authentification, JWT, query string).
_MASKS = (
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|token|access_token|refresh_token|apikey|api_key|jwt)\s*[=:]\s*('[^']*'|\"[^\"]*\"|[^\s&;,]+)"), r"\1=***"),
    (re.compile(r"(?i)\b(authorization)\s*:\s*\S+(\s+\S+)?"), r"\1: ***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), "***"),
    (re.compile(r"(?i)(postgres(?:ql)?://[^:/@\s]+):[^@\s]+@"), r"\1:***@"),
    (re.compile(r"(https?://[^\s?#'\"]+)\?[^\s'\"]*"), r"\1?***"),
)
MAX_LINE = 2000


def mask(text):
    text = str(text)
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text)
    for name in ("PGPASSWORD", "POAD_STEP_TOKEN"):
        value = os.environ.get(name) or ""
        if len(value) >= 4:
            text = text.replace(value, "***")
    return text


def _line(text):
    text = mask(text).replace("\r", " ").replace("\n", " ")
    return text if len(text) <= MAX_LINE else text[:MAX_LINE] + "…[tronqué]"


def debug(text):
    """Détail pour le développeur. L'exécuteur relaie stdout au niveau info et stderr au niveau warn : la ligne va sur
    stdout, marquée « [debug] » (le niveau debug du puits quand l'engine saura lire ce marqueur)."""
    sys.stdout.write("[debug] " + _line(text) + "\n")
    sys.stdout.flush()


def info(text):
    sys.stdout.write(_line(text) + "\n")
    sys.stdout.flush()


def warn(text):
    sys.stderr.write(_line(text) + "\n")
    sys.stderr.flush()


def env(name):
    value = os.environ.get(name, "")
    return value if value.strip() else None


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


# Appels à poad (résultat, fichiers) : à l'engine en direct, jamais par la sortie (HTTP_PROXY posé pour le reste de
# l'étape) : le jeton de l'étape ne passe pas par le proxy
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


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
            with _DIRECT.open(request, timeout=120) as response:
                response.read()
                return
        except urllib.error.HTTPError as error:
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


def report_failure(message, code="step"):
    """Ligne d'erreur visible (warn) et résultat { error: { message, code } } : message déjà nettoyé, code stable."""
    message = mask(message)
    warn("erreur code=%s : %s" % (code, message))
    try:
        body = json.dumps({"error": {"message": message, "code": code}}, ensure_ascii=False).encode("utf-8")
        _send("POST", "/result", body, "application/json")
    except SendError as error:
        warn("poad-step: " + str(error))
        warn("poad-step: l'erreur n'a pas pu être transmise à poad")
