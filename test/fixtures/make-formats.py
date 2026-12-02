#!/usr/bin/env python3
# Fichiers d'essai des lecteurs de source-read (ICS, XLSX, ODS, RSS, Atom, KML, KMZ, GPX) et fichiers piégés
# (archive zip piégée, XXE, « billion laughs »). Bibliothèque standard seulement, sortie déterministe.
#
#   python3 -I test/fixtures/make-formats.py <dossier>
#
# Les classeurs reprennent la structure qu'écrivent Excel (XLSX : chaînes partagées, styles, valeurs calculées des
# formules, zones fusionnées) et LibreOffice (ODS : cellules et lignes répétées, cellules couvertes, paragraphes).

import os
import sys
import zipfile

OUT = sys.argv[1] if len(sys.argv) > 1 else "."
os.makedirs(OUT, exist_ok=True)


def write(name, data):
    path = os.path.join(OUT, name)
    with open(path, "wb") as handle:
        handle.write(data.encode("utf-8") if isinstance(data, str) else data)
    return path


def zip_write(name, members, compression=zipfile.ZIP_DEFLATED):
    path = os.path.join(OUT, name)
    with zipfile.ZipFile(path, "w", compression) as archive:
        for member, content in members:
            info = zipfile.ZipInfo(member, date_time=(2026, 12, 1, 10, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if member == "mimetype" else compression
            archive.writestr(info, content)
    return path


# ---------------------------------------------------------------------------
# ICS : fuseaux (Europe/Paris, nom Windows, VTIMEZONE seul), lignes repliées, échappements, répétitions

ICS = "\r\n".join(
    [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Mairie de Saint-Exemple//Agenda 1.0//FR",
        "X-WR-CALNAME:Agenda culturel",
        "X-WR-TIMEZONE:Europe/Paris",
        "BEGIN:VTIMEZONE",
        "TZID:Europe/Paris",
        "BEGIN:DAYLIGHT",
        "TZOFFSETFROM:+0100",
        "TZOFFSETTO:+0200",
        "TZNAME:CEST",
        "DTSTART:19700329T020000",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU",
        "END:DAYLIGHT",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:+0200",
        "TZOFFSETTO:+0100",
        "TZNAME:CET",
        "DTSTART:19701025T030000",
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU",
        "END:STANDARD",
        "END:VTIMEZONE",
        # Fuseau décrit seulement par le fichier (inconnu de la base tz) : UTC-3 l'hiver, UTC-2 l'été austral
        "BEGIN:VTIMEZONE",
        "TZID:Heure du comptoir",
        "BEGIN:STANDARD",
        "TZOFFSETFROM:-0200",
        "TZOFFSETTO:-0300",
        "DTSTART:20000301T000000",
        "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=1SU",
        "END:STANDARD",
        "BEGIN:DAYLIGHT",
        "TZOFFSETFROM:-0300",
        "TZOFFSETTO:-0200",
        "DTSTART:20001001T000000",
        "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=1SU",
        "END:DAYLIGHT",
        "END:VTIMEZONE",
        # 1. Concert : heure de Paris en hiver, description repliée et échappée, catégories, GEO, alarme
        "BEGIN:VEVENT",
        "UID:concert-2026@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "SUMMARY:Concert de Noël\\, chorale & orgue",
        "DTSTART;TZID=Europe/Paris:20261224T203000",
        "DTEND;TZID=Europe/Paris:20261224T223000",
        "LOCATION:Église Saint-Martin\\; entrée libre",
        "DESCRIPTION:Programme :\\n- Bach\\n- Fauré\\nRéservation conseillée\\, places",
        "  limitées.",
        "CATEGORIES:Musique,Gratuit",
        "CATEGORIES:Famille",
        "GEO:48.8566;2.3522",
        "URL:https://saint-exemple.fr/agenda/concert",
        "STATUS:CONFIRMED",
        "ORGANIZER;CN=\"Service culturel\":mailto:culture@saint-exemple.fr",
        "SEQUENCE:2",
        "BEGIN:VALARM",
        "ACTION:DISPLAY",
        "DESCRIPTION:Rappel (ne doit pas remplacer la description)",
        "TRIGGER:-PT30M",
        "END:VALARM",
        "END:VEVENT",
        # 2. Fête : jour entier, sans fin (un jour)
        "BEGIN:VEVENT",
        "UID:fete-2027@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "DTSTART;VALUE=DATE:20270101",
        "SUMMARY:Jour de l'an",
        "TRANSP:TRANSPARENT",
        "END:VEVENT",
        # 3. Atelier hebdomadaire : heure d'été et d'hiver, une date exclue, une occurrence déplacée, une annulée
        "BEGIN:VEVENT",
        "UID:atelier@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "DTSTART;TZID=Europe/Paris:20261021T180000",
        "DURATION:PT1H30M",
        "RRULE:FREQ=WEEKLY;BYDAY=WE;UNTIL=20261202T170000Z",
        "EXDATE;TZID=Europe/Paris:20261111T180000",
        "SUMMARY:Atelier théâtre",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:atelier@saint-exemple.fr",
        "RECURRENCE-ID;TZID=Europe/Paris:20261118T180000",
        "DTSTAMP:20261120T080000Z",
        "DTSTART;TZID=Europe/Paris:20261119T190000",
        "DTEND;TZID=Europe/Paris:20261119T203000",
        "SUMMARY:Atelier théâtre (déplacé au jeudi)",
        "END:VEVENT",
        "BEGIN:VEVENT",
        "UID:atelier@saint-exemple.fr",
        "RECURRENCE-ID;TZID=Europe/Paris:20261125T180000",
        "DTSTAMP:20261120T080000Z",
        "DTSTART;TZID=Europe/Paris:20261125T180000",
        "STATUS:CANCELLED",
        "SUMMARY:Atelier théâtre (annulé)",
        "END:VEVENT",
        # 4. Conseil municipal : 2e mardi du mois, 4 fois, heure en UTC
        "BEGIN:VEVENT",
        "UID:conseil@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "DTSTART:20270112T173000Z",
        "DTEND:20270112T193000Z",
        "RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=4",
        "SUMMARY:Conseil municipal",
        "END:VEVENT",
        # 5. Réunion Outlook : nom de fuseau Windows
        "BEGIN:VEVENT",
        "UID:outlook-1@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "DTSTART;TZID=Romance Standard Time:20270615T090000",
        "DTEND;TZID=Romance Standard Time:20270615T100000",
        "SUMMARY:Réunion de service",
        "END:VEVENT",
        # 6. Fuseau du fichier seulement (VTIMEZONE) : 15/01/2027 10:00 à UTC-2 (été austral) = 12:00 UTC
        "BEGIN:VEVENT",
        "UID:comptoir@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "DTSTART;TZID=Heure du comptoir:20270115T100000",
        "SUMMARY:Permanence au comptoir",
        "END:VEVENT",
        # 7. Heure flottante (sans fuseau) : X-WR-TIMEZONE du calendrier
        "BEGIN:VEVENT",
        "UID:flottant@saint-exemple.fr",
        "DTSTAMP:20261120T080000Z",
        "DTSTART:20270301T080000",
        "SUMMARY:Marché",
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ]
)

# ---------------------------------------------------------------------------
# XLSX (structure d'Excel)

XLSX_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>"""

XLSX_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>"""


def xlsx_workbook(date1904=False):
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><workbookPr %sdefaultThemeVersion="166925"/><bookViews><workbookView xWindow="0" yWindow="0" windowWidth="28800" windowHeight="12300" activeTab="1"/></bookViews><sheets><sheet name="Lisez-moi" sheetId="1" r:id="rId1"/><sheet name="Mesures 2026" sheetId="2" r:id="rId2"/></sheets><calcPr calcId="191029"/></workbook>""" % (
        'date1904="1" ' if date1904 else ""
    )


XLSX_WORKBOOK_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/><Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>"""

# cellXfs : 0 général, 1 date (14), 2 date-heure perso « dd/mm/yyyy hh:mm » (164), 3 heure (20), 4 pourcentage (10),
# 5 nombre « 0.00 » (2), 6 texte perso avec « d » entre guillemets (165, pas une date)
XLSX_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="2"><numFmt numFmtId="164" formatCode="dd/mm/yyyy\\ hh:mm"/><numFmt numFmtId="165" formatCode="0.0&quot; d&quot;"/></numFmts><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="1"><fill><patternFill patternType="none"/></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="7"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="14" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="20" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="2" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/><xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>"""

SHARED = ["Station", "Relevé le", "Heure", "Température (°C)", "Taux", "", "Statut", "Commentaire", "Nord", "Sud", "ok", "Capteur remplacé", "Station", "Région Nord", "Écart", "Mesures de décembre"]


def xlsx_shared():
    items = []
    for text in SHARED:
        if text == "Capteur remplacé":
            # texte enrichi (plusieurs morceaux) et lecture phonétique ignorée
            items.append('<si><r><t xml:space="preserve">Capteur </t></r><r><rPr><b/></rPr><t>remplacé</t></r><rPh sb="0" eb="1"><t>ほ</t></rPh></si>')
        else:
            items.append("<si><t>%s</t></si>" % text if text else "<si><t/></si>")
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="%d" uniqueCount="%d">%s</sst>' % (len(SHARED), len(SHARED), "".join(items))


def s(index):
    return '<c r="{ref}" t="s"><v>%d</v></c>' % index


def xlsx_sheet2(date1904=False):
    # Ligne 1 : titre fusionné A1:F1 ; ligne 2 vide ; ligne 3 : en-tête (colonne F vide, « Station » en double en G) ;
    # lignes 4 à 7 : données, A4:A5 fusionnées (région), formules avec valeur calculée, erreur, booléen ; ligne 9 : une
    # formule sans valeur calculée.
    offset = 1462 if date1904 else 0
    rows = [
        '<row r="1" spans="1:8"><c r="A1" t="s"><v>15</v></c></row>',
        '<row r="3" spans="1:8"><c r="A3" t="s"><v>0</v></c><c r="B3" t="s"><v>1</v></c><c r="C3" t="s"><v>2</v></c><c r="D3" t="s"><v>3</v></c><c r="E3" t="s"><v>4</v></c><c r="F3" t="s"><v>5</v></c><c r="G3" t="s"><v>12</v></c><c r="H3" t="s"><v>7</v></c></row>',
        '<row r="4" spans="1:8"><c r="A4" t="s"><v>13</v></c><c r="B4" s="1"><v>%d</v></c><c r="C4" s="3"><v>0.375</v></c><c r="D4" s="5"><v>12.5</v></c><c r="E4" s="4"><v>0.25</v></c><c r="F4"><v>3</v></c><c r="G4" t="s"><v>8</v></c><c r="H4" t="inlineStr"><is><t>Relevé « manuel »</t></is></c></row>' % (46365 - offset),
        '<row r="5" spans="1:8"><c r="B5" s="2"><v>%s</v></c><c r="C5" s="3"><v>0.5</v></c><c r="D5" s="5"><f>D4*2</f><v>25</v></c><c r="E5" s="4" t="e"><f>E4/0</f><v>#DIV/0!</v></c><c r="F5" t="b"><v>1</v></c><c r="G5" t="s"><v>9</v></c><c r="H5" t="s"><v>11</v></c></row>' % ("%.6f" % (46366.6875 - offset)),
        '<row r="6" spans="1:8"><c r="A6" t="s"><v>9</v></c><c r="B6" s="1"><v>%d</v></c><c r="D6" s="6"><v>-3.25</v></c><c r="E6" t="e"><v>#N/A</v></c><c r="F6" t="str"><f>IF(D6&lt;0,"gel","ok")</f><v>gel</v></c><c r="G6" t="s"><v>10</v></c></row>' % (46367 - offset),
        '<row r="7" spans="1:8"><c r="A7" t="s"><v>9</v></c><c r="B7" s="1"><v>%d</v></c><c r="D7"><v>1E-3</v></c><c r="F7" t="b"><v>0</v></c></row>' % (46368 - offset),
        '<row r="8" spans="1:8" ht="15" customHeight="1"/>',
        '<row r="9" spans="1:8"><c r="A9" t="s"><v>10</v></c><c r="D9"><f>SUM(D4:D7)</f></c></row>',
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><dimension ref="A1:H9"/><sheetViews><sheetView tabSelected="1" workbookViewId="0"/></sheetViews><sheetFormatPr defaultRowHeight="15"/><cols><col min="1" max="1" width="14" customWidth="1"/></cols><sheetData>'
        + "".join(rows)
        + '</sheetData><mergeCells count="2"><mergeCell ref="A1:F1"/><mergeCell ref="A4:A5"/></mergeCells><pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/></worksheet>'
    )


XLSX_SHEET1 = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Voir la feuille Mesures 2026</t></is></c></row></sheetData></worksheet>'


def xlsx(name, date1904=False, sheet2=None):
    return zip_write(
        name,
        [
            ("[Content_Types].xml", XLSX_CONTENT_TYPES),
            ("_rels/.rels", XLSX_RELS),
            ("docProps/app.xml", '<?xml version="1.0" encoding="UTF-8"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>Microsoft Excel</Application></Properties>'),
            ("xl/workbook.xml", xlsx_workbook(date1904)),
            ("xl/_rels/workbook.xml.rels", XLSX_WORKBOOK_RELS),
            ("xl/theme/theme1.xml", '<?xml version="1.0"?><a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="Office"/>'),
            ("xl/styles.xml", XLSX_STYLES),
            ("xl/sharedStrings.xml", xlsx_shared()),
            ("xl/worksheets/sheet1.xml", XLSX_SHEET1),
            ("xl/worksheets/sheet2.xml", sheet2 if sheet2 is not None else xlsx_sheet2(date1904)),
        ],
    )


# ---------------------------------------------------------------------------
# ODS (structure de LibreOffice)

ODS_NS = 'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" xmlns:number="urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0" xmlns:of="urn:oasis:names:tc:opendocument:xmlns:of:1.2" office:version="1.3"'

ODS_CONTENT = (
    '<?xml version="1.0" encoding="UTF-8"?>\n<office:document-content %s><office:body><office:spreadsheet>' % ODS_NS
    + '<table:table table:name="Résumé" table:style-name="ta1"><table:table-column table:number-columns-repeated="3"/><table:table-row><table:table-cell office:value-type="string"><text:p>Rien ici</text:p></table:table-cell></table:table-row></table:table>'
    + '<table:table table:name="Équipements &amp; lieux" table:style-name="ta1"><table:table-column table:style-name="co1" table:number-columns-repeated="6"/>'
    # en-tête
    + '<table:table-row><table:table-cell office:value-type="string"><text:p>Lieu</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Ouverture</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Horaire</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Capacité</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Accessible</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Notes</text:p></table:table-cell><table:table-cell table:number-columns-repeated="1018"/></table:table-row>'
    # données : quartier fusionné sur deux lignes, formule, pourcentage, paragraphes, espaces
    + '<table:table-row><table:table-cell table:number-rows-spanned="2" office:value-type="string"><text:p>Médiathèque</text:p></table:table-cell><table:table-cell office:value-type="date" office:date-value="2026-09-01"><text:p>01/09/2026</text:p></table:table-cell><table:table-cell office:value-type="time" office:time-value="PT09H30M00S"><text:p>09:30</text:p></table:table-cell><table:table-cell table:formula="of:=40+80" office:value-type="float" office:value="120" calcext:value-type="float" xmlns:calcext="urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0"><text:p>120</text:p></table:table-cell><table:table-cell office:value-type="boolean" office:boolean-value="true"><text:p>VRAI</text:p></table:table-cell><table:table-cell office:value-type="string"><text:p>Fermée le lundi</text:p><text:p>Wi-Fi<text:s text:c="2"/>gratuit</text:p></table:table-cell><table:table-cell table:number-columns-repeated="1018"/></table:table-row>'
    + '<table:table-row><table:covered-table-cell/><table:table-cell office:value-type="date" office:date-value="2026-09-02T14:00:00"><text:p>02/09/2026 14:00</text:p></table:table-cell><table:table-cell/><table:table-cell office:value-type="float" office:value="35.5"><text:p>35,5</text:p></table:table-cell><table:table-cell office:value-type="boolean" office:boolean-value="false"><text:p>FAUX</text:p></table:table-cell><table:table-cell office:value-type="percentage" office:value="0.15"><text:p>15 %</text:p></table:table-cell><table:table-cell table:number-columns-repeated="1018"/></table:table-row>'
    # deux lignes identiques répétées
    + '<table:table-row table:number-rows-repeated="2"><table:table-cell office:value-type="string"><text:p>Gymnase</text:p></table:table-cell><table:table-cell table:number-columns-repeated="2"/><table:table-cell office:value-type="currency" office:currency="EUR" office:value="12"><text:p>12,00 €</text:p></table:table-cell><table:table-cell table:number-columns-repeated="1020"/></table:table-row>'
    # lignes vides répétées par milliers (fin de feuille) : jamais dépliées
    + '<table:table-row table:number-rows-repeated="1048570"><table:table-cell table:number-columns-repeated="1024"/></table:table-row>'
    + "</table:table></office:spreadsheet></office:body></office:document-content>"
)


def ods(name):
    return zip_write(
        name,
        [
            ("mimetype", "application/vnd.oasis.opendocument.spreadsheet"),
            ("META-INF/manifest.xml", '<?xml version="1.0" encoding="UTF-8"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.3"><manifest:file-entry manifest:full-path="/" manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/><manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/></manifest:manifest>'),
            ("content.xml", ODS_CONTENT),
            ("styles.xml", '<?xml version="1.0" encoding="UTF-8"?><office:document-styles %s/>' % ODS_NS),
        ],
    )


# ---------------------------------------------------------------------------
# RSS 2.0 et Atom

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:media="http://search.yahoo.com/mrss/" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>Actualités de Saint-Exemple</title>
    <link>https://saint-exemple.fr/</link>
    <atom:link href="https://saint-exemple.fr/rss" rel="self" type="application/rss+xml"/>
    <description>Les nouvelles de la commune</description>
    <item>
      <title>Travaux rue des Lilas</title>
      <link>https://saint-exemple.fr/actu/1</link>
      <guid isPermaLink="false">actu-1</guid>
      <pubDate>Tue, 01 Dec 2026 09:00:00 +0100</pubDate>
      <dc:creator>Service voirie</dc:creator>
      <category>Voirie</category>
      <category>Circulation</category>
      <description><![CDATA[<p>La rue sera <b>fermée</b> du 7 au 11 décembre.</p>]]></description>
      <media:content url="https://saint-exemple.fr/img/lilas.jpg" type="image/jpeg" width="800"/>
    </item>
    <item>
      <title>Marché de Noël &amp; animations</title>
      <link>https://saint-exemple.fr/actu/2</link>
      <guid isPermaLink="false">actu-2</guid>
      <pubDate>Wed, 02 Dec 2026 10:30:00 +0100</pubDate>
      <dc:creator>Comité des fêtes</dc:creator>
      <category>Fêtes</category>
      <description>Place de la mairie, du 12 au 24 décembre.</description>
      <enclosure url="https://saint-exemple.fr/doc/programme.pdf" length="120034" type="application/pdf"/>
    </item>
    <item>
      <title>Collecte des sapins</title>
      <link>https://saint-exemple.fr/actu/3</link>
      <guid isPermaLink="false">actu-3</guid>
      <pubDate>Thu, 03 Dec 2026 08:00:00 +0100</pubDate>
      <description>Points de collecte du 4 au 18 janvier.</description>
    </item>
  </channel>
</rss>
"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Délibérations</title>
  <id>urn:uuid:60a76c80-d399-11d9-b93C-0003939e0af6</id>
  <updated>2026-12-01T18:30:02Z</updated>
  <entry>
    <title>Budget 2027</title>
    <link href="https://saint-exemple.fr/deliberations/2026-45" rel="alternate"/>
    <id>urn:uuid:1225c695-cfb8-4ebb-aaaa-80da344efa6a</id>
    <updated>2026-12-01T18:30:02Z</updated>
    <author><name>Secrétariat</name></author>
    <summary type="text">Vote du budget primitif.</summary>
  </entry>
  <entry>
    <title>Tarifs de la cantine</title>
    <link href="https://saint-exemple.fr/deliberations/2026-46"/>
    <id>urn:uuid:1225c695-cfb8-4ebb-aaaa-80da344efa6b</id>
    <updated>2026-12-01T18:45:00Z</updated>
    <summary>Revalorisation de 2 %.</summary>
  </entry>
</feed>
"""

# ---------------------------------------------------------------------------
# KML, KMZ

KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">
<Document>
  <name>Équipements</name>
  <Schema name="equipement" id="equipement"><SimpleField type="string" name="code"/><SimpleField type="int" name="places"/></Schema>
  <Folder>
    <name>Parcs</name>
    <Folder>
      <name>Nord</name>
      <Placemark id="parc-1">
        <name>Parc des Tilleuls</name>
        <description><![CDATA[Ouvert de <b>8 h</b> à 20 h]]></description>
        <styleUrl>#vert</styleUrl>
        <ExtendedData>
          <Data name="horaires"><value>8h-20h</value></Data>
          <SchemaData schemaUrl="#equipement"><SimpleData name="code">P01</SimpleData><SimpleData name="places">120</SimpleData></SchemaData>
        </ExtendedData>
        <Polygon>
          <outerBoundaryIs><LinearRing><coordinates>
            2.35,48.85,35 2.36,48.85,35 2.36,48.86,35 2.35,48.86,35 2.35,48.85,35
          </coordinates></LinearRing></outerBoundaryIs>
          <innerBoundaryIs><LinearRing><coordinates>2.352,48.852 2.354,48.852 2.354,48.854 2.352,48.852</coordinates></LinearRing></innerBoundaryIs>
        </Polygon>
      </Placemark>
    </Folder>
    <Placemark>
      <name>Square Victor-Hugo</name>
      <Point><coordinates>2.3412,48.8601,0</coordinates></Point>
      <TimeStamp><when>2026-06-01</when></TimeStamp>
    </Placemark>
  </Folder>
  <Folder>
    <name>Itinéraires</name>
    <Placemark>
      <name>Boucle verte</name>
      <TimeSpan><begin>2026-04-01</begin><end>2026-10-31</end></TimeSpan>
      <LineString><tessellate>1</tessellate><coordinates>2.30,48.80 2.31,48.81 2.32,48.80</coordinates></LineString>
    </Placemark>
    <Placemark>
      <name>Deux arrêts</name>
      <MultiGeometry><Point><coordinates>2.1,48.1</coordinates></Point><Point><coordinates>2.2,48.2</coordinates></Point></MultiGeometry>
    </Placemark>
    <Placemark>
      <name>Trace du coureur</name>
      <gx:Track><when>2026-05-01T08:00:00Z</when><when>2026-05-01T08:01:00Z</when><gx:coord>2.40 48.90 30</gx:coord><gx:coord>2.41 48.91 31</gx:coord></gx:Track>
    </Placemark>
  </Folder>
</Document>
</kml>
"""

# ---------------------------------------------------------------------------
# GPX

GPX = """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="Exemple GPS" xmlns="http://www.topografix.com/GPX/1/1" xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">
  <metadata><name>Randonnée</name></metadata>
  <wpt lat="45.8326" lon="6.8652"><ele>4807</ele><time>2026-07-14T10:00:00Z</time><name>Sommet</name><sym>Summit</sym><type>sommet</type></wpt>
  <wpt lat="45.9000" lon="6.9000"><name>Refuge</name><desc>Gardé de juin à septembre</desc><link href="https://refuge.example/"><text>site</text></link></wpt>
  <rte><name>Accès</name><number>1</number><rtept lat="45.90" lon="6.90"><name>Départ</name></rtept><rtept lat="45.88" lon="6.88"/><rtept lat="45.86" lon="6.87"/></rte>
  <trk><name>Montée</name><type>hiking</type>
    <trkseg>
      <trkpt lat="45.900" lon="6.900"><ele>1000</ele><time>2026-07-14T06:00:00Z</time><extensions><gpxtpx:TrackPointExtension><gpxtpx:hr>110</gpxtpx:hr></gpxtpx:TrackPointExtension></extensions></trkpt>
      <trkpt lat="45.880" lon="6.890"><ele>1500</ele><time>2026-07-14T07:00:00Z</time></trkpt>
    </trkseg>
    <trkseg>
      <trkpt lat="45.860" lon="6.880"><ele>2000</ele><time>2026-07-14T08:00:00Z</time></trkpt>
      <trkpt lat="45.840" lon="6.870"><ele>3000</ele><time>2026-07-14T09:30:00Z</time></trkpt>
    </trkseg>
  </trk>
</gpx>
"""

# ---------------------------------------------------------------------------
# Fichiers piégés

XXE = """<?xml version="1.0"?>
<!DOCTYPE donnees [<!ENTITY secret SYSTEM "file:///etc/passwd">]>
<donnees><ligne><nom>&secret;</nom></ligne><ligne><nom>b</nom></ligne></donnees>
"""

LAUGHS = """<?xml version="1.0"?>
<!DOCTYPE lolz [
 <!ENTITY lol "lol">
 <!ENTITY lol1 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">
 <!ENTITY lol2 "&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;&lol1;">
 <!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">
 <!ENTITY lol4 "&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;&lol3;">
 <!ENTITY lol5 "&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;&lol4;">
 <!ENTITY lol6 "&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;&lol5;">
 <!ENTITY lol7 "&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;&lol6;">
 <!ENTITY lol8 "&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;&lol7;">
 <!ENTITY lol9 "&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;&lol8;">
]>
<rss><channel><item><title>&lol9;</title></item></channel></rss>
"""


def main():
    write("agenda.ics", ICS)
    xlsx("mesures.xlsx")
    xlsx("mesures-1904.xlsx", date1904=True)
    ods("equipements.ods")
    write("actualites.rss", RSS)
    write("deliberations.atom", ATOM)
    write("equipements.kml", KML)
    zip_write("equipements.kmz", [("doc.kml", KML), ("files/vert.png", b"\x89PNG\r\n\x1a\n" + b"\0" * 64)])
    write("randonnee.gpx", GPX)
    # Pièges
    write("xxe.xml", XXE)
    write("billion-laughs.xml", LAUGHS)
    xlsx("xxe.xlsx", sheet2='<?xml version="1.0"?>\n<!DOCTYPE w [<!ENTITY x SYSTEM "file:///etc/passwd">]><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>&x;</t></is></c></row></sheetData></worksheet>')
    # Archive piégée : une feuille de 300 Mio de zéros, compressée environ 1 000 fois
    zeros = b"0" * (300 << 20)
    zip_write("bombe.xlsx", [("[Content_Types].xml", XLSX_CONTENT_TYPES), ("_rels/.rels", XLSX_RELS), ("xl/workbook.xml", xlsx_workbook()), ("xl/_rels/workbook.xml.rels", XLSX_WORKBOOK_RELS), ("xl/worksheets/sheet1.xml", XLSX_SHEET1), ("xl/worksheets/sheet2.xml", zeros)])
    del zeros
    # Trop d'entrées
    zip_write("entrees.kmz", [("doc.kml", KML)] + [("f/%05d.txt" % i, b"") for i in range(10001)], zipfile.ZIP_STORED)


if __name__ == "__main__":
    main()
