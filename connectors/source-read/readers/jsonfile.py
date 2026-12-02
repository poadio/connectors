# Lecteurs JSON, GeoJSON et JSONL, en flux.
#
# JSON et GeoJSON : les éléments du tableau de lignes un par un (json.raw_decode sur un tampon glissant) ; la mémoire
# tient en un élément. Options : format (json ou geojson), root (chemin du tableau de lignes ; GeoJSON : features).
# JSONL : une ligne JSON par ligne de texte ; une ligne illisible est comptée comme problème et écartée.

import json
import re

from .base import Failure
from .paths import parse_path

CHUNK_CHARS = 1 << 20  # lecture du JSON par blocs d'un million de caractères
MAX_ELEMENT_CHARS = 32 << 20  # une ligne JSON (élément du tableau) plus grosse est refusée (mémoire de l'étape)

OPTIONS = ()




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


def first_char(src):
    for char in src.head_text("utf-8-sig"):
        if not char.isspace():
            return char
    return ""


def read_json(src, fmt, root_text):
    if root_text is not None:
        try:
            root = parse_path(root_text)
        except ValueError as error:
            raise Failure("Le paramètre « root » : %s." % error) from None
        label = root_text.strip()
    elif fmt == "geojson" and first_char(src) != "[":
        root, label = ["features"], "features"
    else:
        root, label = [], ""
    handle = src.text("utf-8-sig")
    stream = JsonStream(handle)
    stream.seek_array(root, label)
    yield from enumerate(stream.elements(), 1)


def read_jsonl(src, problems):
    handle = src.text("utf-8-sig", newline=None)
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


def read(src, options, ctx):
    """Contrat commun : options = { format, root }."""
    fmt = options.get("format", "json")
    if fmt == "jsonl":
        yield from read_jsonl(src, ctx.problems)
    else:
        yield from read_json(src, fmt, options.get("root"))
