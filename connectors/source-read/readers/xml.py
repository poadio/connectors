# Lecteur XML générique (et flux RSS / Atom) : une ligne par élément désigné par le chemin des enregistrements.
#
# Options (bloc xml: de la déclaration) :
#   records     chemin des enregistrements : « channel/item » (fin du chemin, à toute profondeur), « /rss/channel/item »
#               (depuis la racine), « atom:entry » (préfixe du document ou de namespaces) ; par défaut, d'après la
#               racine : RSS → channel/item, RSS 1.0 (rdf:RDF) → item, Atom (feed) → entry ; sinon obligatoire
#               (l'échantillon le devine et l'écrit dans la déclaration) ;
#   namespaces  { préfixe: uri } pour désigner un élément par un préfixe que le document n'emploie pas.
#
# Une ligne : attributs « @nom », enfants par nom (« dc:creator » avec le préfixe du document), plusieurs enfants
# du même nom en liste, texte seul → la valeur, texte et attributs → « #text ». DOCTYPE et entités refusés.
# RSS 2.0 (racine <rss>) : pubDate et lastBuildDate (dates RFC 822, « Wed, 02 Dec 2026 10:30:00 +0100 ») rendues
# en date-heure ISO 8601 UTC (« 2026-12-02T09:30:00Z »), comme les heures d'un agenda ; illisible : laissée telle quelle.

import datetime
import email.utils

from .base import Failure, option_keys
from .xmlpull import Path, XmlPull, local, records, uri

OPTIONS = ("records", "namespaces")
ATOM = "http://www.w3.org/2005/Atom"
RSS1 = "http://purl.org/rss/1.0/"
RSS_DATES = ("pubDate", "lastBuildDate")
DETECT_EVENTS = 50000  # événements examinés pour deviner le chemin des enregistrements (échantillon : quelques Mio)


def parse_options(raw):
    raw = option_keys(raw, OPTIONS, "xml")
    out = {"records": None, "namespaces": None}
    records_ = raw.get("records")
    if records_ not in (None, ""):
        if not isinstance(records_, str) or len(records_) > 500:
            raise Failure("xml.records : le chemin des enregistrements, par exemple channel/item.")
        Path(records_)  # vérifie la forme
        out["records"] = records_.strip()
    namespaces = raw.get("namespaces")
    if namespaces not in (None, {}):
        if not isinstance(namespaces, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in namespaces.items()):
            raise Failure("xml.namespaces : { préfixe: \"uri\" }.")
        out["namespaces"] = namespaces
    return out


def rfc822_to_iso(text):
    """Date RFC 822 d'un flux RSS → date-heure ISO 8601 en UTC ; None si elle ne se lit pas (jamais d'exception)."""
    if not isinstance(text, str) or not text.strip() or len(text) > 100:
        return None
    try:
        moment = email.utils.parsedate_to_datetime(text.strip())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if moment is None:
        return None
    if moment.tzinfo is None:  # « -0000 » : heure UTC sans fuseau connu
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc).replace(tzinfo=None).isoformat() + "Z"


def rss_dates(record):
    """Remplace, dans un item RSS, les dates RFC 822 lisibles par leur forme ISO."""
    if isinstance(record, dict):
        for key in RSS_DATES:
            iso = rfc822_to_iso(record.get(key))
            if iso is not None:
                record[key] = iso
    return record


def default_records(root_name):
    """Chemin des enregistrements d'un flux connu, d'après sa racine ; None sinon."""
    name = local(root_name)
    if name == "rss":
        return "channel/item"
    if name == "RDF":
        return "item"
    if name == "feed" and uri(root_name) == ATOM:
        return "entry"
    return None


class _Replay:
    """Rejoue des octets déjà lus, puis la suite du flux."""

    def __init__(self, head, rest):
        self.head = head
        self.rest = rest

    def read(self, n):
        if self.head:
            out, self.head = self.head[:n], self.head[n:]
            return out
        return self.rest.read(n)


def guess_records(stream, ctx):
    """Chemin le plus répété (2 occurrences au moins) d'éléments qui ont des enfants ou des attributs, d'après le
    début du document. Rend (chemin, candidats, octets lus) ; le flux est consommé pendant l'examen."""
    pull = XmlPull(stream, "XML")
    counts = {}
    structured = set()
    stack = []
    seen = 0
    for event in pull.events():
        seen += 1
        if event[0] == "start":
            stack.append(pull.qualified(event[1]))
            if len(stack) >= 2:
                key = "/".join(stack[1:])
                counts[key] = counts.get(key, 0) + 1
                if event[2]:
                    structured.add(key)
            if len(stack) >= 3:
                structured.add("/".join(stack[1:-1]))
        elif event[0] == "end":
            if stack:
                stack.pop()
        if seen > DETECT_EVENTS or ctx.late():
            break
    known = default_records(pull.root or "")
    candidates = sorted(((n, p) for p, n in counts.items() if n >= 2 and p in structured), key=lambda x: (-x[0], x[1].count("/")))
    if known:
        return known, [p for _n, p in candidates[:10]]
    if not candidates:
        return None, []
    # Le plus répété ; à égalité, le moins profond (l'enregistrement plutôt qu'un de ses champs répétés)
    best = candidates[0][1]
    return best, [p for _n, p in candidates[:10]]


def read(src, options, ctx):
    stream = src.binary()
    records_ = options.get("records")
    if records_ is None:
        # Pas de chemin : la racine dit si c'est un flux connu ; en échantillon, on devine sur le début
        head = []

        class Tee:
            def read(self, n):
                data = stream.read(n)
                head.append(data)
                return data

        if ctx.sample:
            guessed, candidates = guess_records(Tee(), ctx)
            ctx.details["candidates"] = candidates
            records_ = guessed
        else:
            pull = XmlPull(Tee(), "XML")
            for event in pull.events():
                if event[0] == "start":
                    break
            records_ = default_records(pull.root or "")
        stream = _Replay(b"".join(head), stream)
        if records_ is None:
            raise Failure("XML : précisez le chemin des enregistrements (xml.records, par exemple channel/item ou records/record).")
    ctx.details["records"] = records_
    pull = XmlPull(stream, "XML")
    path = Path(records_, options.get("namespaces"))
    number = 0
    for record, _name, _context in records(pull, [path], ctx):
        number += 1
        if local(pull.root or "") == "rss":
            record = rss_dates(record)
        yield number, record
    if number == 0:
        ctx.warn("aucun élément « %s » dans le document" % records_)
