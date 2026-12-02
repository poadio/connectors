# Chemins « from » d'une colonne : nom, a.b, centre.coordinates[0], ["clé.avec.point"] — et leur résolution dans
# une ligne (dict, liste). Communs à tous les formats sauf le CSV (colonne d'en-tête ou position « #N »).

import json
import re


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
