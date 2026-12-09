# Lecteur ICS (iCalendar, RFC 5545) : une ligne par événement (VEVENT).
#
# Lu en flux, ligne par ligne : lignes repliées dépliées (une ligne qui commence par une espace ou une tabulation
# continue la précédente), paramètres (« ;TZID=Europe/Paris »), valeurs échappées (\n, \, \; \\).
#
# Champs d'une ligne : uid, summary, description, location, status, categories (liste), url, geo (point GeoJSON),
# dtstart, dtend, all_day, timezone, duration, rrule, rdate, exdate, recurrence_id, sequence, priority, class,
# transp, organizer, organizer_name, created, last_modified, dtstamp, calendar (X-WR-CALNAME).
#
# Dates : un jour entier (VALUE=DATE) donne « AAAA-MM-JJ » ; une heure avec TZID ou en UTC (Z) donne l'instant en
# UTC (« 2026-12-24T09:00:00Z ») ; une heure sans fuseau (« flottante ») reste locale (« 2026-12-24T10:00:00 »),
# sauf si le calendrier déclare X-WR-TIMEZONE. Fuseaux : zoneinfo (base tz de l'image), noms Windows courants
# (« Romance Standard Time »), préfixes à la Mozilla (« /mozilla.org/…/Europe/Paris »), sinon la définition
# VTIMEZONE du fichier (STANDARD/DAYLIGHT et leurs règles).
#
# Répétitions : la règle est gardée telle quelle (colonne rrule), une ligne par événement. Avec l'option
# expand: { until, from? }, chaque occurrence de la fenêtre devient une ligne (champ « instance » : début de
# l'occurrence), EXDATE retirées, RDATE ajoutées, occurrences modifiées (RECURRENCE-ID) remplacées, annulées
# (STATUS:CANCELLED) retirées. Les événements simples restent tous. 5 000 occurrences au plus par événement.

import datetime
import re

from .base import MAX_RECORD_CHARS, Failure, option_keys, positive_int

try:
    import zoneinfo
except ImportError:  # pragma: no cover
    zoneinfo = None

OPTIONS = ("expand",)
EXPAND_KEYS = ("until", "from", "max")
DEFAULT_MAX_OCCURRENCES = 5000
MAX_BUFFERED = 100000  # événements répétés gardés jusqu'à la fin du fichier (mode expand)
MAX_TIMES = 1440  # heures d'occurrence par jour (BYHOUR × BYMINUTE × BYSECOND) ; au-delà, règle non développée
MAX_INTERVAL = 10000  # INTERVAL d'une règle ; au-delà, règle illisible
UTC = datetime.timezone.utc
WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")

# Noms de fuseaux Windows (Outlook, Exchange) les plus courants → IANA
WINDOWS_ZONES = {
    "romance standard time": "Europe/Paris",
    "w. europe standard time": "Europe/Berlin",
    "central europe standard time": "Europe/Budapest",
    "central european standard time": "Europe/Warsaw",
    "e. europe standard time": "Europe/Chisinau",
    "gmt standard time": "Europe/London",
    "greenwich standard time": "Atlantic/Reykjavik",
    "fle standard time": "Europe/Kiev",
    "gtb standard time": "Europe/Bucharest",
    "russian standard time": "Europe/Moscow",
    "eastern standard time": "America/New_York",
    "central standard time": "America/Chicago",
    "mountain standard time": "America/Denver",
    "pacific standard time": "America/Los_Angeles",
    "atlantic standard time": "America/Halifax",
    "sa pacific standard time": "America/Bogota",
    "e. south america standard time": "America/Sao_Paulo",
    "tokyo standard time": "Asia/Tokyo",
    "china standard time": "Asia/Shanghai",
    "india standard time": "Asia/Kolkata",
    "singapore standard time": "Asia/Singapore",
    "arabian standard time": "Asia/Dubai",
    "aus eastern standard time": "Australia/Sydney",
    "new zealand standard time": "Pacific/Auckland",
    "reunion standard time": "Indian/Reunion",
    "utc": "UTC",
    "coordinated universal time": "UTC",
}


# ---------------------------------------------------------------------------
# Options


def _window_point(value, what, end):
    if isinstance(value, str):
        text = value.strip()
        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                day = datetime.date.fromisoformat(text)
                moment = datetime.datetime(day.year, day.month, day.day)
                return moment + datetime.timedelta(days=1) if end else moment  # « until » : le jour entier compte
            moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if moment.tzinfo is not None:
                moment = moment.astimezone(UTC).replace(tzinfo=None)
            return moment
        except ValueError:
            pass
    raise Failure("ics.expand.%s doit être une date AAAA-MM-JJ (ou une date-heure ISO)." % what)


def parse_options(raw):
    raw = option_keys(raw, OPTIONS, "ics")
    expand = raw.get("expand")
    if expand is None or expand is False:
        return {"expand": None}
    if not isinstance(expand, dict):
        raise Failure("ics.expand : { until: \"AAAA-MM-JJ\", from?: \"AAAA-MM-JJ\" } (fenêtre où développer les répétitions).")
    unknown = sorted(set(expand) - set(EXPAND_KEYS))
    if unknown:
        raise Failure("ics.expand : clé(s) inconnue(s) : %s (connues : %s)." % (", ".join(unknown), ", ".join(EXPAND_KEYS)))
    if expand.get("until") in (None, ""):
        raise Failure("ics.expand.until est obligatoire : la fin de la fenêtre (une répétition sans fin ne se développe pas à l'infini).")
    until = _window_point(expand["until"], "until", True)
    start = _window_point(expand["from"], "from", False) if expand.get("from") not in (None, "") else None
    if start is not None and start >= until:
        raise Failure("ics.expand : « from » doit précéder « until ».")
    if until - (start or until - datetime.timedelta(days=1)) > datetime.timedelta(days=366 * 50):
        raise Failure("ics.expand : fenêtre de 50 ans au plus.")
    maximum = positive_int(expand.get("max", DEFAULT_MAX_OCCURRENCES), "ics.expand.max", 1, 100000)
    return {"expand": {"from": start, "until": until, "max": maximum}}


# ---------------------------------------------------------------------------
# Lignes : dépliage, découpage, échappements


def logical_lines(handle):
    current = None
    size = 0
    for raw in handle:
        line = raw.rstrip("\r\n")
        if line[:1] in (" ", "\t") and current is not None:
            current.append(line[1:])
            size += len(line)
            if size > MAX_RECORD_CHARS:
                raise Failure("ICS illisible : une ligne dépliée dépasse %d Mio." % (MAX_RECORD_CHARS >> 20))
            continue
        if current is not None:
            yield "".join(current)
        current = [line] if line.strip() else None
        size = len(line)
    if current is not None:
        yield "".join(current)


def parse_line(line):
    """« DTSTART;TZID=Europe/Paris:20261224T100000 » → ("DTSTART", {"TZID": ["Europe/Paris"]}, "20261224T100000")."""
    n = len(line)
    i = 0
    while i < n and line[i] not in ";:":
        i += 1
    name = line[:i].strip().upper()
    params = {}
    while i < n and line[i] == ";":
        i += 1
        j = i
        while j < n and line[j] not in "=;:":
            j += 1
        key = line[i:j].strip().upper()
        values = []
        if j < n and line[j] == "=":
            j += 1
            while True:
                if j < n and line[j] == '"':
                    k = line.find('"', j + 1)
                    if k < 0:
                        k = n
                    values.append(line[j + 1 : k])
                    j = k + 1
                else:
                    k = j
                    while k < n and line[k] not in ",;:":
                        k += 1
                    values.append(line[j:k])
                    j = k
                if j < n and line[j] == ",":
                    j += 1
                    continue
                break
        params[key] = values
        i = j
    value = line[i + 1 :] if i < n and line[i] == ":" else ""
    return name, params, value


def unescape(value):
    if "\\" not in value:
        return value
    out = []
    i = 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append("\n" if nxt in "nN" else nxt)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def split_list(value):
    """Valeurs séparées par des virgules non échappées."""
    parts = re.split(r"(?<!\\),", value)
    return [unescape(p).strip() for p in parts if p.strip()]


# ---------------------------------------------------------------------------
# Dates, durées, fuseaux


class Moment:
    """Une date ICS : kind = date | utc | zoned | floating ; local = datetime naïf (heure locale de l'événement)."""

    __slots__ = ("kind", "local", "tz", "tzid")

    def __init__(self, kind, local, tz=None, tzid=None):
        self.kind = kind
        self.local = local
        self.tz = tz
        self.tzid = tzid

    def instant(self):
        """Datetime UTC naïf (date : minuit), pour comparer."""
        if self.kind in ("utc",):
            return self.local
        if self.kind == "zoned":
            return self.local.replace(tzinfo=self.tz).astimezone(UTC).replace(tzinfo=None)
        return self.local

    def iso(self):
        if self.kind == "date":
            return self.local.date().isoformat()
        if self.kind == "floating":
            return self.local.isoformat()
        return self.instant().isoformat() + "Z"

    def key(self):
        return self.local.date() if self.kind == "date" else self.instant()

    def shifted(self, local):
        return Moment(self.kind, local, self.tz, self.tzid)


_DATE_RE = re.compile(r"(\d{4})(\d{2})(\d{2})")
_DATETIME_RE = re.compile(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z?)")
_DURATION_RE = re.compile(r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


def parse_duration(text):
    match = _DURATION_RE.fullmatch(text.strip().upper())
    if not match or text.strip().upper() in ("P", "PT", "-P", "+P"):
        return None
    sign, weeks, days, hours, minutes, seconds = match.groups()
    delta = datetime.timedelta(weeks=int(weeks or 0), days=int(days or 0), hours=int(hours or 0), minutes=int(minutes or 0), seconds=int(seconds or 0))
    return -delta if sign == "-" else delta


class VTimezone(datetime.tzinfo):
    """Fuseau décrit par le fichier (VTIMEZONE) : décalage de la dernière bascule (STANDARD/DAYLIGHT) avant l'heure."""

    def __init__(self, tzid, parts):
        self.tzid = tzid
        self.parts = parts  # [(début local, décalage vers, règle ou None, rdates)]
        self._cache = {}

    def _onsets(self, year):
        if year in self._cache:
            return self._cache[year]
        found = []
        limit = datetime.datetime(year + 1, 1, 1)
        for start, offset, rule, rdates in self.parts:
            if start <= limit:
                found.append((start, offset))
            for extra in rdates:
                if extra <= limit:
                    found.append((extra, offset))
            if rule:
                try:
                    for occurrence in iter_rule(rule, start, limit, 2000):
                        if occurrence.year >= year - 1:
                            found.append((occurrence, offset))
                except (Unsupported, ValueError, OverflowError):
                    pass
        found.sort(key=lambda x: x[0])
        self._cache[year] = found
        return found

    def utcoffset(self, dt):
        if dt is None:
            return datetime.timedelta(0)
        naive = dt.replace(tzinfo=None)
        best = None
        for onset, offset in self._onsets(naive.year):
            if onset <= naive:
                best = offset
        if best is None and self.parts:
            best = min(self.parts, key=lambda p: p[0])[1]
        return best or datetime.timedelta(0)

    def dst(self, dt):
        return datetime.timedelta(0)

    def tzname(self, dt):
        return self.tzid


def parse_offset(text):
    match = re.fullmatch(r"([+-])(\d{2})(\d{2})(\d{2})?", text.strip())
    if not match:
        return None
    delta = datetime.timedelta(hours=int(match[2]), minutes=int(match[3]), seconds=int(match[4] or 0))
    return -delta if match[1] == "-" else delta


class Zones:
    def __init__(self, ctx):
        self.ctx = ctx
        self.defined = {}  # TZID → VTimezone (définitions du fichier)
        self.locations = {}  # TZID → X-LIC-LOCATION
        self._cache = {}

    def define(self, tzid, location, parts):
        self.defined[tzid] = VTimezone(tzid, parts) if parts else None
        if location:
            self.locations[tzid] = location
        self._cache.pop(tzid, None)

    @staticmethod
    def _zoneinfo(name):
        if zoneinfo is None or not name:
            return None
        try:
            return zoneinfo.ZoneInfo(name)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
            return None

    def get(self, tzid):
        if tzid in self._cache:
            return self._cache[tzid]
        found = self._zoneinfo(tzid.strip())
        if found is None and "/" in tzid:
            parts = [p for p in tzid.strip().split("/") if p]
            for n in (3, 2, 1):
                if len(parts) >= n:
                    found = self._zoneinfo("/".join(parts[-n:]))
                    if found:
                        break
        if found is None:
            found = self._zoneinfo(WINDOWS_ZONES.get(tzid.strip().lower(), ""))
        if found is None and tzid in self.locations:
            found = self._zoneinfo(self.locations[tzid])
        if found is None and self.defined.get(tzid) is not None:
            found = self.defined[tzid]
        if found is None:
            self.ctx.warn_once("tz:" + tzid, "fuseau inconnu « %s » (ni dans la base tz, ni décrit par VTIMEZONE) : heures gardées sans fuseau" % tzid[:80])
        self._cache[tzid] = found
        return found


def parse_moment(prop, zones, default_tz=None):
    """(params, valeur) → Moment, ou None si illisible."""
    params, value = prop
    text = value.strip()
    kind = (params.get("VALUE") or [""])[0].upper()
    if kind == "DATE" or (len(text) == 8 and _DATE_RE.fullmatch(text)):
        match = _DATE_RE.fullmatch(text[:8])
        if not match:
            return None
        try:
            return Moment("date", datetime.datetime(int(match[1]), int(match[2]), int(match[3])))
        except ValueError:
            return None
    match = _DATETIME_RE.fullmatch(text)
    if not match:
        return None
    try:
        local = datetime.datetime(int(match[1]), int(match[2]), int(match[3]), int(match[4]), int(match[5]), min(59, int(match[6])))
    except ValueError:
        return None
    if match[7]:
        return Moment("utc", local)
    tzid = (params.get("TZID") or [None])[0]
    if tzid:
        tz = zones.get(tzid)
        return Moment("zoned", local, tz, tzid) if tz is not None else Moment("floating", local, None, tzid)
    if default_tz is not None:
        return Moment("zoned", local, default_tz[1], default_tz[0])
    return Moment("floating", local)


def moments(props, name, zones, default_tz):
    """Toutes les dates d'une propriété répétable (EXDATE, RDATE : plusieurs lignes, listes séparées par des virgules)."""
    out = []
    for params, value in props.get(name, ()):
        if (params.get("VALUE") or [""])[0].upper() == "PERIOD":
            zones.ctx.warn_once("rdate-period", "%s en période (VALUE=PERIOD) : ignoré" % name)
            continue
        for part in value.split(","):
            moment = parse_moment((params, part), zones, default_tz)
            if moment is not None:
                out.append(moment)
    return out


# ---------------------------------------------------------------------------
# Règles de répétition (RRULE) : FREQ YEARLY, MONTHLY, WEEKLY, DAILY, HOURLY, MINUTELY ; INTERVAL, COUNT, UNTIL,
# BYMONTH, BYMONTHDAY, BYYEARDAY, BYDAY (avec rang : 2MO, -1FR), BYHOUR, BYMINUTE, BYSECOND, BYSETPOS, WKST.
# BYWEEKNO et SECONDLY ne sont pas développés (la règle reste dans sa colonne).


class Unsupported(Exception):
    pass


def parse_rrule(text):
    rule = {}
    for part in text.strip().split(";"):
        if not part.strip():
            continue
        key, _, value = part.partition("=")
        rule[key.strip().upper()] = value.strip()
    freq = rule.get("FREQ", "").upper()
    if freq not in ("YEARLY", "MONTHLY", "WEEKLY", "DAILY", "HOURLY", "MINUTELY"):
        raise Unsupported("FREQ=%s" % (freq or "?"))
    if "BYWEEKNO" in rule:
        raise Unsupported("BYWEEKNO")

    def ints(key, low, high):
        if key not in rule:
            return None
        values = []
        for item in rule[key].split(","):
            number = int(item)
            if number == 0 or abs(number) < low or abs(number) > high:
                raise ValueError(key)
            values.append(number)
        return values

    out = {"freq": freq, "interval": max(1, int(rule.get("INTERVAL", "1") or 1))}
    if out["interval"] > MAX_INTERVAL:
        raise ValueError("INTERVAL")
    out["count"] = int(rule["COUNT"]) if rule.get("COUNT") else None
    out["until"] = rule.get("UNTIL")
    out["bymonth"] = ints("BYMONTH", 1, 12)
    out["bymonthday"] = ints("BYMONTHDAY", 1, 31)
    out["byyearday"] = ints("BYYEARDAY", 1, 366)
    out["bysetpos"] = ints("BYSETPOS", 1, 366)
    # Valeurs dédoublonnées et dans leur plage (sinon règle illisible) : le produit des trois listes est borné
    for key, high in (("BYHOUR", 23), ("BYMINUTE", 59), ("BYSECOND", 60)):
        if key in rule:
            values = sorted({int(x) for x in rule[key].split(",")})
            if not values or values[0] < 0 or values[-1] > high:
                raise ValueError(key)
            out[key.lower()] = values
        else:
            out[key.lower()] = None
    combos = 1
    for key in ("byhour", "byminute", "bysecond"):
        combos *= len(out[key] or [0])
    if combos > MAX_TIMES:
        raise Unsupported("BYHOUR × BYMINUTE × BYSECOND au-delà de %d heures par jour" % MAX_TIMES)
    byday = None
    if "BYDAY" in rule:
        byday = []
        for item in rule["BYDAY"].split(","):
            match = re.fullmatch(r"([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)", item.strip().upper())
            if not match:
                raise ValueError("BYDAY")
            byday.append((int(match[1]) if match[1] else None, WEEKDAYS.index(match[2])))
    out["byday"] = byday
    out["wkst"] = WEEKDAYS.index(rule.get("WKST", "MO").upper()) if rule.get("WKST", "MO").upper() in WEEKDAYS else 0
    return out


def _month_len(year, month):
    nxt = datetime.date(year + (month == 12), month % 12 + 1, 1)
    return (nxt - datetime.date(year, month, 1)).days


def _weekdays_in(first, last, byday):
    """Jours de [first, last] qui répondent à BYDAY (rang relatif à cette plage)."""
    out = set()
    for ordinal, weekday in byday:
        days = []
        day = first + datetime.timedelta(days=(weekday - first.weekday()) % 7)
        while day <= last:
            days.append(day)
            day += datetime.timedelta(days=7)
        if ordinal is None:
            out.update(days)
        elif 0 < ordinal <= len(days):
            out.add(days[ordinal - 1])
        elif ordinal < 0 and -ordinal <= len(days):
            out.add(days[ordinal])
    return out


def _month_days(year, month, rule, start):
    length = _month_len(year, month)
    first = datetime.date(year, month, 1)
    last = datetime.date(year, month, length)
    mdays = None
    if rule["bymonthday"]:
        mdays = {datetime.date(year, month, d if d > 0 else length + d + 1) for d in rule["bymonthday"] if (d if d > 0 else length + d + 1) in range(1, length + 1)}
    wdays = _weekdays_in(first, last, rule["byday"]) if rule["byday"] else None
    if mdays is not None and wdays is not None:
        return mdays & {d for d in mdays if any(d.weekday() == w for _o, w in rule["byday"])}
    if mdays is not None:
        return mdays
    if wdays is not None:
        return wdays
    return {datetime.date(year, month, start.day)} if start.day <= length else set()


def _year_days(year, rule, start):
    if rule["byyearday"]:
        size = 366 if _month_len(year, 2) == 29 else 365
        days = set()
        for n in rule["byyearday"]:
            index = n if n > 0 else size + n + 1
            if 1 <= index <= size:
                days.add(datetime.date(year, 1, 1) + datetime.timedelta(days=index - 1))
        if rule["bymonth"]:
            days = {d for d in days if d.month in rule["bymonth"]}
        if rule["byday"]:
            days = {d for d in days if any(d.weekday() == w for _o, w in rule["byday"])}
        return days
    if rule["byday"] and not rule["bymonth"] and not rule["bymonthday"]:
        return _weekdays_in(datetime.date(year, 1, 1), datetime.date(year, 12, 31), rule["byday"])
    if rule["bymonthday"] or rule["byday"]:
        days = set()
        for month in rule["bymonth"] or range(1, 13):
            days |= _month_days(year, month, rule, start)
        return days
    days = set()
    for month in rule["bymonth"] or [start.month]:
        if start.day <= _month_len(year, month):
            days.add(datetime.date(year, month, start.day))
    return days


def _times(rule, start):
    hours = rule["byhour"] or [start.hour]
    minutes = rule["byminute"] or [start.minute]
    seconds = rule["bysecond"] or [start.second]
    return sorted(datetime.time(h, m, s) for h in hours for m in minutes for s in seconds if 0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60)


def _setpos(items, positions):
    if not positions:
        return items
    out = []
    for p in positions:
        index = p - 1 if p > 0 else len(items) + p
        if 0 <= index < len(items):
            out.append(items[index])
    return sorted(set(out))


def iter_rule(rule, start, until, limit):
    """Occurrences (datetimes naïfs, heure locale) de la règle à partir de start, jusqu'à until (exclu) ; le début
    compte toujours pour la première (RFC 5545). `limit` : occurrences au plus. COUNT et UNTIL de la règle :
    rule["until_local"] (déjà converti dans l'heure de l'événement)."""
    count = rule["count"]
    rule_until = rule.get("until_local")
    produced = 0
    interval = rule["interval"]
    freq = rule["freq"]
    periods = 0

    def emit(moment):
        nonlocal produced
        produced += 1
        return moment

    if rule_until is not None and start > rule_until:
        return
    produced += 1
    yield start
    if (count is not None and produced >= count) or produced >= limit:
        return
    times = _times(rule, start)
    if freq in ("HOURLY", "MINUTELY"):
        step = datetime.timedelta(hours=interval) if freq == "HOURLY" else datetime.timedelta(minutes=interval)
        current = start
        while True:
            current += step
            periods += 1
            if current >= until or (rule_until is not None and current > rule_until) or periods > 2_000_000:
                return
            if rule["bymonth"] and current.month not in rule["bymonth"]:
                continue
            if rule["byday"] and not any(current.weekday() == w for _o, w in rule["byday"]):
                continue
            if rule["bymonthday"] and current.day not in {d if d > 0 else _month_len(current.year, current.month) + d + 1 for d in rule["bymonthday"]}:
                continue
            if freq == "MINUTELY" and rule["byhour"] and current.hour not in rule["byhour"]:
                continue
            yield emit(current)
            if (count is not None and produced >= count) or produced >= limit:
                return
    day = start.date()
    if freq == "WEEKLY":
        period_start = day - datetime.timedelta(days=(day.weekday() - rule["wkst"]) % 7)
    elif freq == "MONTHLY":
        period_start = day.replace(day=1)
    elif freq == "YEARLY":
        period_start = day.replace(month=1, day=1)
    else:
        period_start = day
    while True:
        periods += 1
        if periods > 200000:
            return
        if datetime.datetime.combine(period_start, datetime.time()) >= until:
            return
        if rule_until is not None and datetime.datetime.combine(period_start, datetime.time()) > rule_until:
            return
        if freq == "YEARLY":
            days = _year_days(period_start.year, rule, start)
        elif freq == "MONTHLY":
            days = set() if rule["bymonth"] and period_start.month not in rule["bymonth"] else _month_days(period_start.year, period_start.month, rule, start)
        elif freq == "WEEKLY":
            wanted = [w for _o, w in rule["byday"]] if rule["byday"] else [start.weekday()]
            days = {period_start + datetime.timedelta(days=(w - rule["wkst"]) % 7) for w in wanted}
            if rule["bymonth"]:
                days = {d for d in days if d.month in rule["bymonth"]}
        else:  # DAILY
            days = {period_start}
            if rule["bymonth"] and period_start.month not in rule["bymonth"]:
                days = set()
            if days and rule["byday"] and period_start.weekday() not in [w for _o, w in rule["byday"]]:
                days = set()
            if days and rule["bymonthday"]:
                length = _month_len(period_start.year, period_start.month)
                if period_start.day not in {d if d > 0 else length + d + 1 for d in rule["bymonthday"]}:
                    days = set()
        candidates = sorted(datetime.datetime.combine(d, t) for d in days for t in times)
        candidates = _setpos(candidates, rule["bysetpos"])
        for moment in candidates:
            if moment <= start:
                continue
            if moment >= until or (rule_until is not None and moment > rule_until):
                return
            yield emit(moment)
            if (count is not None and produced >= count) or produced >= limit:
                return
        # Période suivante
        if freq == "YEARLY":
            period_start = period_start.replace(year=period_start.year + interval)
        elif freq == "MONTHLY":
            months = period_start.month - 1 + interval
            period_start = datetime.date(period_start.year + months // 12, months % 12 + 1, 1)
        elif freq == "WEEKLY":
            period_start += datetime.timedelta(weeks=interval)
        else:
            period_start += datetime.timedelta(days=interval)
        if period_start.year > 9000:
            return


# ---------------------------------------------------------------------------
# Lecture


def _first(props, name):
    found = props.get(name)
    return found[0] if found else None


def _text(props, name):
    prop = _first(props, name)
    if prop is None:
        return None
    value = unescape(prop[1]).strip()
    return value or None


def _int(props, name):
    text = _text(props, name)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


class Event:
    __slots__ = ("number", "record", "start", "end", "duration", "rule", "rdates", "exdates", "recurrence", "uid", "cancelled")


def build_event(number, props, zones, cal, ctx):
    default_tz = cal.get("tz")
    ev = Event()
    ev.number = number
    ev.uid = _text(props, "UID")
    start = parse_moment(_first(props, "DTSTART"), zones, default_tz) if _first(props, "DTSTART") else None
    if _first(props, "DTSTART") and start is None:
        ctx.problems.add(number, "dtstart", _first(props, "DTSTART")[1], "date ICS illisible")
    end = None
    duration = None
    if _first(props, "DTEND"):
        end = parse_moment(_first(props, "DTEND"), zones, default_tz)
        if end is None:
            ctx.problems.add(number, "dtend", _first(props, "DTEND")[1], "date ICS illisible")
    elif _first(props, "DURATION"):
        duration = parse_duration(_first(props, "DURATION")[1])
        if duration is None:
            ctx.problems.add(number, "duration", _first(props, "DURATION")[1], "durée ICS illisible")
        elif start is not None:
            end = start.shifted(start.local + duration)
    elif start is not None and start.kind == "date":
        end = start.shifted(start.local + datetime.timedelta(days=1))  # un jour entier sans fin : ce jour-là
    if start is not None and end is not None and duration is None:
        duration = end.local - start.local if end.kind == start.kind and start.kind != "zoned" else end.instant() - start.instant()
    ev.start, ev.end, ev.duration = start, end, duration
    rrule_text = _first(props, "RRULE")[1].strip() if _first(props, "RRULE") else None
    ev.rule = rrule_text
    ev.rdates = moments(props, "RDATE", zones, default_tz)
    ev.exdates = moments(props, "EXDATE", zones, default_tz)
    recurrence = _first(props, "RECURRENCE-ID")
    ev.recurrence = parse_moment(recurrence, zones, default_tz) if recurrence else None
    status = _text(props, "STATUS")
    ev.cancelled = (status or "").upper() == "CANCELLED"

    categories = []
    for _params, value in props.get("CATEGORIES", ()):
        categories.extend(split_list(value))
    geo = None
    geo_text = _first(props, "GEO")
    if geo_text:
        parts = re.split(r"[;,]", geo_text[1].strip())
        try:
            lat, lon = float(parts[0]), float(parts[1])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                geo = {"type": "Point", "coordinates": [lon, lat]}
            else:
                raise ValueError
        except (ValueError, IndexError):
            ctx.problems.add(number, "geo", geo_text[1], "GEO illisible (attendu : latitude;longitude)")
    organizer = _first(props, "ORGANIZER")
    organizer_mail = None
    organizer_name = None
    if organizer:
        organizer_mail = re.sub(r"^mailto:", "", organizer[1].strip(), flags=re.I) or None
        organizer_name = (organizer[0].get("CN") or [None])[0]

    def stamp(name):
        prop = _first(props, name)
        if not prop:
            return None
        moment = parse_moment(prop, zones, None)
        return moment.iso() if moment else None

    record = {
        "uid": ev.uid,
        "summary": _text(props, "SUMMARY"),
        "description": _text(props, "DESCRIPTION"),
        "location": _text(props, "LOCATION"),
        "status": status,
        "categories": categories or None,
        "url": _text(props, "URL"),
        "geo": geo,
        "dtstart": start.iso() if start else None,
        "dtend": end.iso() if end else None,
        "all_day": start.kind == "date" if start else None,
        "timezone": start.tzid if start else None,
        "duration": _iso_duration(duration) if duration is not None else None,
        "rrule": rrule_text,
        "rdate": [m.iso() for m in ev.rdates] or None,
        "exdate": [m.iso() for m in ev.exdates] or None,
        "recurrence_id": ev.recurrence.iso() if ev.recurrence else None,
        "sequence": _int(props, "SEQUENCE"),
        "priority": _int(props, "PRIORITY"),
        "class": _text(props, "CLASS"),
        "transp": _text(props, "TRANSP"),
        "organizer": organizer_mail,
        "organizer_name": organizer_name,
        "created": stamp("CREATED"),
        "last_modified": stamp("LAST-MODIFIED"),
        "dtstamp": stamp("DTSTAMP"),
        "calendar": cal.get("name"),
    }
    ev.record = record
    return ev


def _iso_duration(delta):
    seconds = int(delta.total_seconds())
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    out = sign + "P" + ("%dD" % days if days else "")
    clock = ("%dH" % hours if hours else "") + ("%dM" % minutes if minutes else "") + ("%dS" % secs if secs else "")
    if clock:
        out += "T" + clock
    return out if out not in ("P", "-P") else "PT0S"


def read(src, options, ctx):
    handle = src.text("utf-8-sig", newline="")
    zones = Zones(ctx)
    expand = options.get("expand")
    cal = {}
    stack = []
    props = None  # propriétés de l'événement en cours
    tz_block = None  # VTIMEZONE en cours : { tzid, location, parts, current }
    number = 0
    events = 0
    buffered = {}  # uid → { "master": Event, "overrides": {clé: Event} } (expand)
    buffered_count = 0
    seen_calendar = False
    for line in logical_lines(handle):
        name, params, value = parse_line(line)
        if name == "BEGIN":
            component = value.strip().upper()
            stack.append(component)
            if component == "VCALENDAR":
                seen_calendar = True
            elif component == "VEVENT" and len(stack) >= 2 and stack[-2] == "VCALENDAR":
                props = {}
            elif component == "VTIMEZONE":
                tz_block = {"tzid": None, "location": None, "parts": [], "current": None}
            elif component in ("STANDARD", "DAYLIGHT") and tz_block is not None:
                tz_block["current"] = {}
            continue
        if name == "END":
            component = value.strip().upper()
            if not stack or stack[-1] != component:
                ctx.warn_once("ics-nesting", "ICS : END:%s sans BEGIN correspondant (ignoré)" % component[:30])
                if component in stack:
                    while stack and stack[-1] != component:
                        stack.pop()
                else:
                    continue
            stack.pop()
            if component == "VEVENT" and props is not None:
                number += 1
                events += 1
                ev = build_event(number, props, zones, cal, ctx)
                props = None
                if expand is None:
                    yield number, ev.record
                elif ev.recurrence is None and not ev.rule and not ev.rdates:
                    yield number, dict(ev.record, instance=ev.record["dtstart"])
                else:
                    entry = buffered.setdefault(ev.uid or ("sans-uid-%d" % number), {"master": None, "overrides": {}})
                    if ev.recurrence is None:
                        entry["master"] = ev
                    else:
                        entry["overrides"][ev.recurrence.key()] = ev
                    buffered_count += 1
                    if buffered_count > MAX_BUFFERED:
                        raise Failure("ICS : plus de %d événements répétés à développer : réduisez la fenêtre ou lisez sans expand." % MAX_BUFFERED)
                if ctx.late():
                    break
            elif component in ("STANDARD", "DAYLIGHT") and tz_block is not None and tz_block["current"] is not None:
                part = tz_block["current"]
                start = part.get("DTSTART")
                offset = parse_offset(part.get("TZOFFSETTO", ""))
                if start and offset is not None:
                    moment = _DATETIME_RE.fullmatch(start.strip())
                    try:
                        local = datetime.datetime(int(moment[1]), int(moment[2]), int(moment[3]), int(moment[4]), int(moment[5]), min(59, int(moment[6]))) if moment else None
                    except ValueError:
                        local = None  # date impossible (mois 13…) : cette partie du fuseau est ignorée
                    if local is not None:
                        rule = None
                        if part.get("RRULE"):
                            try:
                                rule = parse_rrule(part["RRULE"])
                                rule["until_local"] = _rule_until_local(rule["until"], local, None)
                            except (Unsupported, ValueError):
                                rule = None
                        rdates = []
                        for item in part.get("RDATE", "").split(","):
                            found = _DATETIME_RE.fullmatch(item.strip())
                            if found:
                                try:
                                    rdates.append(datetime.datetime(int(found[1]), int(found[2]), int(found[3]), int(found[4]), int(found[5]), min(59, int(found[6]))))
                                except ValueError:
                                    pass
                        tz_block["parts"].append((local, offset, rule, rdates))
                tz_block["current"] = None
            elif component == "VTIMEZONE" and tz_block is not None:
                if tz_block["tzid"]:
                    zones.define(tz_block["tzid"], tz_block["location"], tz_block["parts"])
                tz_block = None
            continue
        if not stack:
            continue
        top = stack[-1]
        if props is not None and top == "VEVENT":
            props.setdefault(name, []).append((params, value))
        elif top == "VCALENDAR":
            if name == "X-WR-CALNAME":
                cal["name"] = unescape(value).strip() or None
            elif name == "X-WR-TIMEZONE":
                tz = zones.get(value.strip())
                if tz is not None:
                    cal["tz"] = (value.strip(), tz)
        elif top == "VTIMEZONE" and tz_block is not None:
            if name == "TZID":
                tz_block["tzid"] = value.strip()
            elif name == "X-LIC-LOCATION":
                tz_block["location"] = value.strip()
        elif top in ("STANDARD", "DAYLIGHT") and tz_block is not None and tz_block["current"] is not None:
            tz_block["current"][name] = value
    if not seen_calendar:
        raise Failure("Fichier ICS illisible : pas de BEGIN:VCALENDAR (ce n'est pas un calendrier iCalendar).")
    ctx.details["events"] = events
    if expand is not None:
        yield from _expanded(buffered, expand, number, ctx)


def _rule_until_local(until_text, start_local, start):
    """UNTIL de la règle, ramené dans l'heure locale de l'événement (datetime naïf), ou None."""
    if not until_text:
        return None
    text = until_text.strip()
    match = _DATETIME_RE.fullmatch(text)
    if match:
        moment = datetime.datetime(int(match[1]), int(match[2]), int(match[3]), int(match[4]), int(match[5]), min(59, int(match[6])))
        if match[7] and start is not None and start.kind == "zoned":
            return moment.replace(tzinfo=UTC).astimezone(start.tz).replace(tzinfo=None)
        return moment
    match = _DATE_RE.fullmatch(text[:8])
    if match:
        return datetime.datetime(int(match[1]), int(match[2]), int(match[3]), 23, 59, 59)
    return None


def _window_contains(moment, expand):
    """La fenêtre (from, until) s'applique à l'instant UTC (date : minuit, heure flottante : telle quelle)."""
    point = moment.instant() if moment.kind != "date" else moment.local
    if expand["from"] is not None and point < expand["from"]:
        return False
    return point < expand["until"]


def _expanded(buffered, expand, number, ctx):
    for uid, entry in buffered.items():
        master = entry["master"]
        overrides = dict(entry["overrides"])
        if master is None or master.start is None:
            # Occurrences modifiées sans l'événement d'origine : gardées telles quelles
            for ev in overrides.values():
                if not ev.cancelled and ev.start is not None and _window_contains(ev.start, expand):
                    yield ev.number, dict(ev.record, instance=ev.recurrence.iso() if ev.recurrence else ev.record["dtstart"])
            continue
        start = master.start
        # Borne du calcul, dans l'heure de l'événement, avec un jour de marge (la fenêtre est jugée ensuite)
        until_local = expand["until"] + datetime.timedelta(days=1)
        if start.kind == "zoned":
            until_local = expand["until"].replace(tzinfo=UTC).astimezone(start.tz).replace(tzinfo=None) + datetime.timedelta(days=1)
        occurrences = []
        if master.rule:
            try:
                rule = parse_rrule(master.rule)
                rule["until_local"] = _rule_until_local(rule["until"], start.local, start)
                occurrences = list(iter_rule(rule, start.local, until_local, expand["max"]))
                if len(occurrences) >= expand["max"]:
                    ctx.warn_once("ics-max", "ICS : un événement a plus de %d occurrences dans la fenêtre : les suivantes sont écartées (expand.max)" % expand["max"])
            except Unsupported as error:
                ctx.problems.add(master.number, "rrule", master.rule, "règle non développée (%s non pris en charge) : événement gardé une fois" % error)
                occurrences = [start.local]
            except (ValueError, OverflowError):
                ctx.problems.add(master.number, "rrule", master.rule, "règle illisible : événement gardé une fois")
                occurrences = [start.local]
        else:
            occurrences = [start.local]
        seen = set()
        moments_ = []
        for local in occurrences:
            moment = start.shifted(local)
            if moment.key() not in seen:
                seen.add(moment.key())
                moments_.append(moment)
        for extra in master.rdates:
            moment = extra if extra.kind == start.kind else start.shifted(extra.local)
            if moment.key() not in seen:
                seen.add(moment.key())
                moments_.append(moment)
        excluded = set()
        for m in master.exdates:
            if start.kind == "date":
                excluded.add(m.local.date())
            elif m.kind in ("floating", "date"):
                excluded.add(start.shifted(m.local).key())  # sans fuseau : l'heure de l'événement
            else:
                excluded.add(m.key())
        moments_.sort(key=lambda m: m.key())
        for moment in moments_:
            key = moment.key()
            if key in excluded:
                continue
            override = overrides.pop(key, None)
            if override is not None:
                if override.cancelled or override.start is None or not _window_contains(override.start, expand):
                    continue
                yield override.number, dict(override.record, instance=moment.iso())
                continue
            if not _window_contains(moment, expand):
                continue
            end = moment.shifted(moment.local + master.duration) if master.duration is not None else None
            record = dict(master.record)
            record["dtstart"] = moment.iso()
            if end is not None:
                record["dtend"] = end.iso()
            record["instance"] = moment.iso()
            yield master.number, record
        # Occurrences modifiées qui ne tombent sur aucune occurrence calculée (déplacées, règle tronquée)
        for override in overrides.values():
            if not override.cancelled and override.start is not None and _window_contains(override.start, expand):
                yield override.number, dict(override.record, instance=override.recurrence.iso() if override.recurrence else override.record["dtstart"])
