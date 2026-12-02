# Socle commun des lecteurs de source-read : erreurs, journal, bornes, contrat.
#
# Contrat d'un lecteur (un module par format, readers/<format>.py) :
#
#   OPTIONS : tuple des clés d'options acceptées (paramètre « options » de l'étape, bloc origin.<format> de la
#             déclaration d'une source) ;
#   parse_options(raw) -> dict    vérifie les options (dict déjà décodé, ou None) ; Failure en français sinon ;
#   read(src, options, ctx)       générateur de (rang, ligne) : rang à partir de 1, ligne = dict ordonné
#                                 { champ: valeur } (valeurs JSON : texte, nombre, booléen, None, liste, objet,
#                                 géométrie GeoJSON). Les chemins « from » des colonnes s'y résolvent comme en JSON.
#
# Toujours en flux : la mémoire tient en une ligne (plus, pour les tableurs, la table des chaînes partagées), quelle
# que soit la taille de la source. Bibliothèque standard seulement.
#
# ctx (Context) porte le journal, les problèmes (valeurs écartées, gardées à null), les bornes et ce que le lecteur
# veut dire à l'échantillon (ctx.details : feuilles d'un classeur, chemin des enregistrements d'un XML…).

import os
import sys
import tempfile
import time


class Failure(Exception):
    """Échec de l'étape : message en français, rendu à poad tel quel."""


def log(message):
    """Avertissement ou erreur : stderr (niveau warn au puits de logs)."""
    print(message, file=sys.stderr, flush=True)


def info(message):
    """Avancement : stdout (niveau info au puits de logs)."""
    print(message, file=sys.stdout, flush=True)


# Bornes communes
MAX_RECORD_CHARS = 32 << 20  # une ligne (enregistrement XML, événement) plus grosse est refusée
MAX_DEPTH = 200  # profondeur d'imbrication XML
SPOOL_LIMIT = 1 << 30  # un classeur ou un KMZ lu par une adresse est d'abord copié sur le disque de l'étape : 1 Gio au plus
SAMPLE_SPOOL_LIMIT = 512 << 20


class Context:
    """Ce que voit un lecteur : options générales, problèmes, journal, détails pour l'échantillon."""

    def __init__(self, problems, sample=False, deadline=None, workdir=None):
        self.problems = problems
        self.sample = sample
        self.deadline = deadline  # time.monotonic() au-delà duquel l'échantillon s'arrête
        self.details = {}
        self.workdir = workdir or os.environ.get("POAD_WORKDIR") or tempfile.gettempdir()
        self._warned = set()

    def info(self, message):
        info(message)

    def warn(self, message):
        log(message)

    def warn_once(self, key, message):
        """Un avertissement par sorte (pas un par ligne)."""
        if key in self._warned:
            return
        self._warned.add(key)
        log(message)

    def late(self):
        return self.deadline is not None and time.monotonic() > self.deadline

    @property
    def spool_limit(self):
        return SAMPLE_SPOOL_LIMIT if self.sample else SPOOL_LIMIT


def option_keys(raw, known, label):
    """Options d'un format : un objet, clés connues seulement (les autres sont refusées, avec la liste)."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise Failure("Les options %s doivent être un objet { %s }." % (label, ", ".join(known)))
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise Failure("Option(s) %s inconnue(s) : %s (connues : %s)." % (label, ", ".join(unknown), ", ".join(known) or "aucune"))
    return raw


def positive_int(value, what, minimum=1, maximum=1 << 31):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
        raise Failure("%s doit être un entier entre %d et %d." % (what, minimum, maximum))
    return value
