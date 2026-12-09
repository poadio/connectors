# Connecteurs poad

Catalogue déclaratif des connecteurs des *flows* poad.

Un flow enchaîne des étapes ; chaque étape lourde est un conteneur Docker indépendant, qui peut tourner en local, sur Fly, Kubernetes ou Scaleway. Ce dépôt ne contient pas de moteur : il décrit, une fiche par connecteur, **comment exécuter** l'étape (image épinglée, paramètres, identifiant, ressources) et **comment dessiner son formulaire** dans l'éditeur. Le moteur n'a aucun code propre à un connecteur : tout ce qu'il sait d'un connecteur est dans sa fiche.

```
categories.json              groupes de la palette de l'éditeur
credentials/<type>.json      types d'identifiants
connectors/<id>/fiche.json   fiche du connecteur (+ run.sh si besoin)
lib/poad-step.sh             aide shell commune, montée dans chaque conteneur
schema/*.schema.json         schémas JSON (2020-12) des trois sortes de fichiers
scripts/validate.ts          validation de tout le catalogue
scripts/build-index.ts       produit dist/catalog.json
scripts/versions.ts          majeures gardées, compatibilité avec la dernière publication
test/catalog.test.ts         tests
```

## Commandes

```sh
bun install
bun run validate   # vérifie tout le catalogue, liste chaque erreur avec son fichier, sort en 1 s'il y en a
bun test           # tests du validateur, de l'index et de lib/poad-step.sh
bun run build      # écrit dist/catalog.json (lit le catalogue publié précédent, voir « Versions et publication »)
POAD_CONNECTORS_PREVIOUS=none bun run build              # hors ligne, sans catalogue précédent
POAD_CONNECTORS_PREVIOUS=chemin/catalog.json bun run build   # avec un catalogue publié précis
```

`dist/catalog.json` réunit tout le catalogue en un fichier : `{ version, schema_version, categories, credentials, connectors, lib }` (`schema_version` : 1, le `schema` annoncé par le permalink de poad). Chaque connecteur est sa fiche, plus `scriptContent` (le texte du script) quand elle en déclare un, et `modulesContent` (`{ chemin: texte }`) pour ses modules ; `lib` contient `poad-step.sh`. Les catégories sont triées par `order`, les identifiants par `type`, les connecteurs par `id` puis par version, et le fichier ne porte aucun horodatage : deux constructions du même dépôt sont identiques à l'octet près.

## Versions et publication

Une étape de flow nomme `id@x.y.z`. Le moteur prend la plus récente version **de la même majeure** : `http-request@1.0.0` tourne avec la dernière 1.x publiée.

- **Toutes les majeures restent publiées.** Les sources n'ont qu'une fiche par connecteur. Quand une fiche passe en 2.0.0, la construction reprend la dernière 1.x du catalogue publié précédent, qui reste donc dans `dist/catalog.json` à côté de la 2.0.0, avec son script et ses modules. Les flows qui nomment une 1.x ne changent pas.
- **Compatibilité dans une majeure.** Comparée à la dernière publication de la même majeure, une fiche est refusée si elle retire un paramètre, change le type d'un paramètre, ajoute un paramètre obligatoire sans défaut (ou rend obligatoire sans défaut un paramètre existant), ou fait reculer sa version. Dans tous ces cas, il faut monter la majeure. Ajouter un paramètre facultatif, changer un libellé, une aide ou une image se fait en mineure ou en correctif.
- **Catalogue publié précédent** : `POAD_CONNECTORS_PREVIOUS=<fichier>` (ce que fait la CI, à partir de la branche `publication`), `POAD_CONNECTORS_PREVIOUS=none` (aucun), sinon `latest.json` puis `<commit>/catalog.json` de la branche `publication` sur GitHub, sha256 vérifié. Sans publication encore : rien à reprendre.
- **Publication (CI)** : à chaque poussée verte sur `main`, le job `publish` dépose `dist/catalog.json` sur la branche `publication`, sous `<commit>/catalog.json`, et y écrit `latest.json` = `{ commit, sha256, schema, built_at }`. Le job n'utilise que le `GITHUB_TOKEN` (`contents: write`), sans autre secret. Il ajoute un commit à chaque fois, sans jamais forcer la poussée, et les publications passent une à la fois (`concurrency`).
- **Côté poad** : le permalink de poad (`poadio/permalink`, `poad.json` › `catalogs.flows` = `{ schema, commit, sha256, min_engine }`) désigne la publication que les engines prennent. Le service flows la relit toutes les heures par la sortie de l'engine, la vérifie (sha256, schéma, `min_engine`) et la range dans `_poad.catalogs`. Un composant déjà utilisé par un flow garde son image, son script, ses modules, sa bibliothèque, son identifiant et sa connexion jusqu'à l'accord du projet (épinglage). Voir `docs/flows-catalog.md` de l'engine.

## Connecteurs fournis

| id | catégorie | image | rôle |
| --- | --- | --- | --- |
| `http-request` | internet | `curlimages/curl:8.11.1` | requête HTTP, rend code, en-têtes et corps |
| `postgres` | database | `postgres:17.2-alpine` | requête SQL, rend les lignes en JSON |
| `mediainfo` | video | `alpine:3.20.3` | durée, codec et dimensions d'un média (**provisoire**, voir plus bas) |
| `gdal` | geo | `ghcr.io/osgeo/gdal:ubuntu-small-3.13.3@sha256:…` | GDAL : vecteur vers fichier (GeoPackage, GeoJSON, Shapefile zippé, FlatGeobuf, CSV, KML) ou table PostGIS du projet, raster vers GeoTIFF / COG, description (couches, champs, SRS, emprise) dans la sortie |
| `source-read` | file | `python:3.14.10-alpine3.24` | lit un JSON, GeoJSON, CSV, JSONL, ICS, XLSX, ODS, XML (RSS, Atom), KML, KMZ ou GPX (fichier reçu, fichier envoyé ou adresse, gzip reconnu), rend un échantillon (`sample`) ou les colonnes déclarées dans `rows.jsonl` ou les charge en flux dans la base (`load`) |
| `custom-image` | code | choisie par l'utilisateur | n'importe quelle image Docker |

## Fiche d'un connecteur

`connectors/<id>/fiche.json`, en JSON strict (pas de commentaires). Exemple abrégé :

```json
{
  "id": "http-request",
  "version": "1.0.0",
  "name": "Requête HTTP",
  "description": "Appelle une adresse HTTP ou HTTPS et rend le code, les en-têtes et le corps de la réponse.",
  "category": "internet",
  "tags": ["api", "téléchargement"],
  "image": "curlimages/curl:8.11.1",
  "script": "run.sh",
  "command": ["sh", "/poad/run.sh"],
  "parameters": [
    { "key": "url", "label": "Adresse", "type": "text", "required": true, "env": "HTTP_URL", "placeholder": "https://…" },
    { "key": "method", "label": "Méthode", "type": "choice", "options": ["GET", "POST"], "default": "GET", "env": "HTTP_METHOD" },
    { "key": "body", "label": "Corps", "type": "code", "language": "json", "env": "HTTP_BODY", "showIf": { "method": ["POST"] } }
  ],
  "credential": { "type": "http_header", "required": false, "env": { "name": "HTTP_AUTH_HEADER", "value": "HTTP_AUTH_VALUE" } },
  "outputs": [{ "key": "status", "type": "number", "description": "Code HTTP" }],
  "produces": ["file"],
  "resources": { "cpu": 0.5, "memory": "256Mi" },
  "timeout": 300
}
```

| champ | obligatoire | règle |
| --- | --- | --- |
| `id` | oui | égal au nom du dossier ; `^[a-z][a-z0-9-]{0,62}$` ; unique |
| `version` | oui | semver strict (`1.0.0`, `1.2.0-beta.1`) |
| `name`, `description` | oui | texte affiché dans la palette ; `description` tient en une phrase |
| `category` | oui | `id` d'une catégorie de `categories.json` |
| `tags` | non | mots-clés pour la recherche |
| `kind` | non | `image` (défaut) ou `custom` |
| `image` | oui | image **épinglée** (voir ci-dessous) ; `null` uniquement avec `kind: "custom"` |
| `script` | non | fichier du dossier du connecteur, monté en `/poad/run.sh` ; shell, ou Python s'il se termine par `.py` (voir « Ajouter un connecteur ») |
| `modules` | non | fichiers du dossier du connecteur montés à côté du script, en `/poad/<chemin>` (`readers/ics.py`) : modules d'un script Python. Le validateur vérifie leur présence, leur syntaxe, et qu'aucun `.py` du dossier n'est oublié (flows 0.11+) |
| `command` | non | commande du conteneur ; par défaut `["sh", "/poad/run.sh"]` s'il y a un script, sinon la commande de l'image. Le point d'entrée de l'image est conservé |
| `parameters` | oui | champs du formulaire (liste éventuellement vide) |
| `credential` | non | identifiant utilisé par l'étape |
| `outputs` | non | clés du résultat : `key`, `type` (`string`, `number`, `boolean`, `object`, `array`), `description` |
| `produces` | non | `["file"]` si l'étape peut déposer des fichiers |
| `resources` | oui | `cpu` (cœurs, fraction permise) et `memory` (`256Mi`, `2Gi`) |
| `timeout` | oui | durée maximale, en secondes |

Aucune autre clé n'est acceptée.

### Image épinglée

Une étape doit donner le même résultat demain qu'aujourd'hui : l'image est donc toujours épinglée.

- accepté : un tag qui commence par une version précise, au moins `majeur.mineur` (`8.11.1`, `17.2-alpine`, `v1.4.2`), ou un digest (`nom@sha256:…`, `nom:tag@sha256:…`) ;
- refusé : pas de tag, `latest`, `stable`, `edge`…, ou une version vague (`postgres:17`, `node:lts-alpine`).

Un tag reste déplaçable par celui qui publie l'image ; seul le digest est immuable. Pour une image dont le tag n'a pas de numéro de version, utiliser le digest.

Avant d'ajouter une image, vérifier qu'elle existe : `docker manifest inspect <image>`.

### Paramètres

Chaque paramètre a une `key` (`^[a-z][a-z0-9_]*$`, unique dans la fiche), un `label`, un `type`, et un `env` : le nom de la variable d'environnement qui porte sa valeur dans le conteneur. Facultatifs : `required`, `default`, `help`, `placeholder`, `showIf`.

| type | champ du formulaire | clés propres | valeur dans la variable |
| --- | --- | --- | --- |
| `text` | ligne de texte | | le texte |
| `number` | nombre | `min`, `max` | écriture décimale (`1000`, `0.5`) |
| `boolean` | case à cocher | | `true` ou `false` |
| `choice` | liste | `options` : chaînes ou `{ "value", "label" }` | la valeur choisie |
| `code` | éditeur de code | `language` | le texte |
| `sql` | éditeur SQL | | le texte |
| `pairs` | liste clé / valeur | | objet JSON de chaînes : `{"Accept":"text/csv"}` |

Un paramètre facultatif laissé vide et sans `default` n'est pas transmis : sa variable est absente. Les scripts traitent une variable vide comme absente.

`default` doit être du type du paramètre (pour `choice`, une des options ; pour `number`, entre `min` et `max` ; pour `pairs`, un objet de chaînes).

`showIf` n'affiche le champ que si d'autres paramètres ont certaines valeurs : `{ "method": ["POST", "PUT"] }` ou `{ "mode": "rows" }`. Chaque clé citée doit être un paramètre de la fiche ; si c'est un `choice`, les valeurs doivent être de ses options.

### Variables d'environnement

Un nom de variable respecte `^[A-Z][A-Z0-9_]*$`. Sont interdits :

- tout nom qui commence par `POAD_` (réservé au moteur) ;
- `PATH`, `HOME`, `LD_PRELOAD`, `LD_LIBRARY_PATH`, `NODE_OPTIONS`, `BASH_ENV`, `ENV`, `IFS` (ils changeraient le comportement du conteneur).

Deux paramètres, ou un paramètre et un champ d'identifiant, ne peuvent pas viser la même variable.

### Connecteur « custom »

`custom-image` est l'étape « n'importe quelle image Docker ». C'est le seul cas où une fiche n'a pas d'image : `"kind": "custom"` et `"image": null`. Ses paramètres `image`, `command` et `env` sont lus par le moteur lui-même, ils n'ont donc pas de variable `env`. Une fiche `custom` ne peut déclarer ni `script`, ni `command`, ni `credential`, et doit avoir un paramètre `image` de type `text`, obligatoire.

## Types d'identifiants

`credentials/<type>.json` :

```json
{
  "type": "postgres",
  "name": "PostgreSQL",
  "fields": [
    { "key": "host", "label": "Hôte", "kind": "text", "required": true },
    { "key": "port", "label": "Port", "kind": "number", "required": true, "default": 5432 },
    { "key": "password", "label": "Mot de passe", "kind": "secret", "required": true }
  ]
}
```

`kind` vaut `text`, `number`, `boolean` ou `secret`. Un secret n'a jamais de valeur par défaut. `type` est égal au nom du fichier et suit `^[a-z][a-z0-9_]{0,62}$` : minuscules, chiffres et soulignés, jamais de tiret. C'est la règle de la colonne `_poad.credentials.type` de l'engine : un type qui ne la respecte pas ne pourrait pas être enregistré.

Types fournis : `postgres`, `mysql`, `s3`, `sftp`, `http_header`, `api_key`.

Dans une fiche, `credential.env` associe des clés de champs à des variables d'environnement (mêmes règles de nommage que les paramètres). Chaque clé doit exister dans le type. `credential.required` dit si l'étape peut tourner sans identifiant.

## Catégories

`categories.json` : `{ "version": 1, "categories": [{ "id", "label", "icon", "order" }] }`. `icon` est un nom d'icône [lucide](https://lucide.dev/icons/), `order` fixe l'ordre dans la palette.

## Contrat d'exécution

Le moteur lance le conteneur de l'étape avec :

- les **paramètres** dans leurs variables `env`, l'**identifiant** dans les siennes. Rien n'est jamais interpolé dans une commande shell : une valeur ne peut pas devenir du code ;
- `POAD_STEP_URL` : adresse de rappel de l'étape (`https://…/flows/v1/steps/<id>`) ;
- `POAD_STEP_TOKEN` : jeton à usage unique, valable pour cette seule étape ;
- `POAD_WORKDIR` (`/work`) : dossier de travail vide, où l'utilisateur de l'image doit pouvoir écrire ;
- `/poad/run.sh` (le script de la fiche) et `/poad/poad-step.sh` montés en lecture seule.

L'étape **rend son résultat en appelant poad**, pas par ses journaux :

```
POST $POAD_STEP_URL/result
Authorization: Bearer $POAD_STEP_TOKEN
Content-Type: application/json

{ "output": { … } }                  succès
{ "error": { "message": "…" } }      échec
```

- un code de sortie non nul sans rappel est un échec ;
- ce qui est écrit sur stdout et stderr est le journal de l'étape, jamais son résultat ;
- un fichier produit s'envoie par `PUT $POAD_STEP_URL/files/<nom>`, avec le même jeton ;
- un fichier d'une étape précédente arrive par un paramètre : son adresse.

### lib/poad-step.sh

Script POSIX `sh` à sourcer en tête de `run.sh`. Il n'a besoin que de `od`, `awk` et de `curl` (ou, à défaut, `wget`) ; pas de `jq`.

```sh
#!/bin/sh
set -eu
. /poad/poad-step.sh

[ -n "${DEMO_NAME:-}" ] || poad_fail "Le paramètre « name » est obligatoire."
poad_output "{\"greeting\":$(poad_json_string "Bonjour $DEMO_NAME")}"
```

| fonction | effet |
| --- | --- |
| `poad_output <json>` | envoie `{ "output": <json> }` |
| `poad_output_file <chemin>` | idem, la valeur JSON est lue dans un fichier (gros résultats) |
| `poad_fail <message>` | écrit le message dans le journal, envoie `{ "error": { "message": … } }`, sort en 1 |
| `poad_file <chemin> [nom]` | dépose un fichier ; le nom n'accepte que lettres, chiffres, `.`, `-`, `_` |
| `poad_json_string [texte]` | écrit le texte en chaîne JSON, guillemets compris ; sans argument, lit l'entrée standard |

Les fonctions d'envoi échouent avec un message clair si `POAD_STEP_URL` ou `POAD_STEP_TOKEN` manque, ou si poad ne répond pas 2xx. `poad_json_string` produit de l'ASCII pur : guillemets, antislash et caractères de contrôle sont échappés, les caractères non ASCII sont écrits en `\uXXXX`, un octet qui n'est pas de l'UTF-8 valide devient `�`.

Le `wget` de busybox ne sait faire que GET et POST : `poad_file` (PUT) demande une image qui contient `curl` ou GNU wget.

## Limites connues des connecteurs

**http-request**

- `body` est le corps en texte, tronqué à 256 Kio (`body_truncated`) ; sans `save_as`, la suite n'est même pas téléchargée (1.2.1) et `body_size` est la taille annoncée par `Content-Length` (262145 sans elle). Un corps qui contient des octets nuls est tenu pour binaire et n'est pas rendu (`body_binary`) ; `save_as` le dépose en fichier, entier.
- `body_json` n'est présent que si la réponse se déclare JSON, n'a pas été tronquée et est réellement du JSON en UTF-8 valide.
- Les en-têtes de réponse sont rendus en minuscules, sans les octets non ASCII ; un en-tête répété est réuni par une virgule.
- Un code ≥ 400 fait échouer l'étape, sauf `fail_on_error: false`.
- Les redirections ne sont suivies que sur demande ; les en-têtes ajoutés sont alors renvoyés à la nouvelle adresse (curl retient `Authorization` si l'hôte change).

**postgres**

- En mode `rows`, la requête est enveloppée dans une CTE et agrégée par `json_agg` : une seule instruction, qui rend des lignes (`SELECT`, `VALUES`, ou `INSERT` / `UPDATE` / `DELETE … RETURNING`). Pas de `WITH … INSERT/UPDATE/DELETE` imbriqué, pas de commentaire après le point-virgule final.
- Le résultat tient en mémoire : `max_rows` (1000 par défaut) le borne, `truncated` signale la coupe. Les valeurs suivent `json_agg` : un `bigint` ou un `numeric` au-delà de 2^53 perd en précision côté lecteur JSON, les dates sont des chaînes.
- Le mode `execute` lance le SQL tel quel dans une transaction et ne rend aucune ligne.
- Le SQL ne passe jamais par l'interpréteur de psql (postgres 1.0.1) : lu dans l'environnement par `\getenv`, il est envoyé au serveur comme une valeur par `\gexec`. Une méta-commande (`\!`, `\o |…`, `\g |…`, `\copy … program`) n'est donc jamais exécutée dans le conteneur : le serveur répond par une erreur de syntaxe. Le tout part en une seule requête, donc en une seule transaction, dans les deux modes.

**http-request** : avec une connexion (`connection`), le chemin ne peut contenir aucun segment `.` ou `..` (même écrit `%2e`, ou entre `%2f`) ni `\`, et curl l'envoie tel quel (`path-as-is`) : il ne peut sortir de `/v1/connections/<nom>` vers une autre connexion ou une autre route de la sortie (1.2.1). Les en-têtes réservés sont refusés dans `headers` comme dans l'en-tête de l'identifiant : `X-Poad-*` (jeton de sortie, utilisateur…), `Host`, `Proxy-*`, `Connection`, `Content-Length`, `Transfer-Encoding`, `TE`, `Upgrade`, `Keep-Alive`, `Trailer`, `Forwarded`, `X-Forwarded-*`. `public_only` (1.1.0) refuse une adresse interne avant toute requête et à chaque redirection (mêmes règles que source-read et meta), et se connecte à l'adresse vérifiée (`--resolve`) ; l'en-tête du credential ne suit pas une redirection vers un autre hôte. poad le pose pour l'étape « télécharger » d'une source avec credential.

**source-read**

Paramètres : une origine parmi `input` (chemin sous `/files/in`, `<étape>/<fichier>`), `object` (objet du Stockage, `<bucket>/<chemin>` : un bucket du projet écrit tel quel, chemin calculable comme `depots/{{ trigger.record.name }}`, ou `poad-sources/<chemin>` pour un fichier envoyé ; lu en flux par `GET $POAD_STEP_URL/object` avec le jeton de l'étape, flows 0.12.1+ pour tout bucket, source-read 1.3.3) et `url` (adresse http(s) lue en flux, `headers` sans secret), `format` (`json`, `geojson`, `csv`, `jsonl`, `ics`, `xlsx`, `ods`, `xml`, `kml`, `kmz`, `gpx`), `columns` (`{ "<colonne>": { "from": "<chemin>", "transform": "<nom>" } }`), `root` (JSON, GeoJSON), `csv` (CSV), `options` (autres formats) et `sample` facultatifs. Résultat : `{ rows, file: "rows.jsonl", problems: { count, examples } }` ; le fichier est écrit dans `$POAD_FILES_OUT` (ou déposé par `PUT …/files/rows.jsonl` si ce dossier manque).

- Lecture en flux : CSV et JSONL ligne à ligne ; JSON et GeoJSON élément par élément du tableau de lignes (`json.raw_decode` sur un tampon glissant). Mesuré dans l'image, limite mémoire 64 Mio : GeoJSON de 104 Mio (35 000 polygones) en 4 s, 29 Mio de mémoire au plus ; JSON de 5 Mio (35 000 lignes) en 0,3 s. La mémoire suit la plus grosse ligne, pas le fichier : une Feature seule de 15 Mio (700 000 sommets) monte à 196 Mio ; d'où 512 Mio dans la fiche, et une ligne (élément du tableau) de plus de 32 Mio refusée.
- `from` : chemin à points et crochets (`a.b`, `coordinates[0]`, `tags[-1]`, `["clé.avec.point"]`) ; absent, c'est le nom de la colonne. GeoJSON : une ligne par Feature ; `geometry` est la géométrie, `properties.x` une propriété, `x` un raccourci de `properties.x` (pour `id`, `type`, `bbox` : la propriété si elle existe, sinon le membre de la Feature). CSV : nom de la colonne d'en-tête (exact, puis sans espaces autour ; en double, la première) ou sa position `"#1"` (1 = première colonne), seule façon de désigner une colonne dont l'en-tête est vide (index exporté par pandas) ou en double (la seconde « Prime Video ») ; `"#N"` est toujours une position, même si une colonne s'appelle ainsi. Hérités : un numéro (`0` = première) et `colonne_N` pour une colonne d'en-tête vide (relu comme `"#N"`, avec une ligne de journal). Une colonne absente fait échouer l'étape, avec l'en-tête lu.
- `root` : chemin du tableau de lignes. Par défaut, la racine si c'est un tableau, sinon `features` en GeoJSON ; un JSON dont la racine est un objet demande `root`. La suite du document après le tableau n'est pas lue.
- `csv` : `delimiter` (un caractère ; `"\t"` ou `"tab"` pour la tabulation), `header` (défaut `true`), `encoding` (défaut `utf-8`, BOM retiré ; `windows-1252`, `latin-1`…), `quote`. Sans `delimiter` : celui de `,` `;` tabulation `|` qui découpe les 50 premières lignes en un même nombre de champs, `,` sinon. Un champ vide vaut `null`.
- `transform` : `text`, `trim` (vide → `null`), `number` (virgule décimale et espaces de milliers acceptés), `integer` (refuse `12.5`), `boolean` (`true/false`, `oui/non`, `vrai/faux`, `yes/no`, `1/0`…), `date` (`AAAA-MM-JJ`, `JJ/MM/AAAA`, `AAAA/MM/JJ`, date-heure ISO ; rendue en ISO, une heure avec fuseau passe en UTC `…Z`), `geojson` (géométrie, ou texte GeoJSON, rendue en texte GeoJSON pour `ST_GeomFromGeoJSON` ; une Feature donne sa géométrie), `json` (valeur telle quelle). Sans `transform` : la valeur telle quelle.
- Valeur absente → `null`. Valeur non convertible → `null` et un problème compté ; l'étape n'échoue pas. 20 exemples au plus (`{ row, column, value, message }`, valeur tronquée à 80 caractères). En JSONL, une ligne illisible est ignorée et comptée.
- Échecs : fichier absent (les fichiers reçus sont listés), chemin hors de `/files/in`, format inconnu, aucune colonne, transformation inconnue, JSON illisible ou tronqué, `root` introuvable ou qui n'est pas un tableau, fichier mal encodé.
- Le journal ne cite aucune valeur lue : nombre de lignes, durée, mémoire, problèmes par colonne.
- Fichiers piégés (1.3.4) : zones fusionnées XLSX balayées ligne à ligne (la mémoire suit le nombre de zones, jamais leur hauteur), colonnes bornées à 16 384, référence de ligne de plus de 7 chiffres ignorée, cellule `r="123"` (sans lettre) placée après la précédente ; un texte XML d'un seul tenant de plus de 32 Mio est refusé (XML, KML, GPX, ODS, XLSX). `load` : la réponse de la base pendant le COPY est lue sans bloquer (un enregistrement TLS 1.3 sans donnée, ticket de session, ne fige plus le chargement). ICS : `BYHOUR`/`BYMINUTE`/`BYSECOND` dédoublonnés et bornés (au-delà de 1 440 heures par jour, règle non développée), `INTERVAL` de 10 000 au plus ; une règle ou une date de fuseau impossible ne fait plus échouer la lecture (événement gardé une fois, problème signalé).
- `load` (1.1.0) : identifiant de l'exécution (`{{ execution.id }}`) et credential `project-db`. Les lignes ne passent plus par `rows.jsonl` : elles partent en flux, par paquets d'un Mio, dans `COPY _poad.source_rows (doc) FROM STDIN` (une transaction : lignes d'une tentative précédente retirées, `poad.source_run` posé, tout ou rien ; une erreur de lecture au milieu annule le COPY). Le client Postgres est dans `run.py` (protocole v3, SCRAM-SHA-256, md5, TLS selon `PGSSLMODE`) : bibliothèque standard, mot de passe jamais dans une ligne de commande ni au journal. Aucun fichier d'étape : pas de plafond de taille (mesuré : 1,5 million de lignes CSV, ~110 Mo, 7 s, 41 Mio de mémoire au plus). Résultat : `{ rows, loaded: true, problems }`.
- Garde des adresses (1.2.0) : `url` (et chaque redirection, 5 au plus) doit viser internet. Le nom est résolu par l'étape, chaque adresse jugée avec les règles de meta (réseaux privés, boucle locale, lien local, CGNAT, multicast ; IPv6 : `::1`, `fc00::/7`, `fe80::/10`, `::ffff:a.b.c.d` et `64:ff9b::/96` jugés sur leur IPv4, `64:ff9b:1::/48` refusé ; noms sans point, `localhost`, `*.internal`, `*.svc`, l'hôte de l'engine), puis la connexion part vers l'adresse **vérifiée** (pas de seconde résolution : pas de rebinding DNS), avec SNI, `Host` et vérification du certificat sur le nom d'origine. Refus : « Adresse interne refusée (<hôte>) ».
- Position d'une colonne CSV (1.2.1) : `from: "#1"` désigne la première colonne ; c'est ce qu'écrit l'assistant de la console pour un en-tête vide ou en double. `colonne_N` (écrit par meta 1.42.0 pour un en-tête vide, et refusé par source-read 1.2.0) est relu comme `"#N"`.
- Lecteurs (1.3.0) : un module par format dans `readers/` (déclarés dans `modules`), même contrat : `parse_options(brut)` puis `read(source, options, ctx)` qui rend les lignes une à une (mémoire bornée), bibliothèque standard seulement (`zipfile`, `xml.parsers.expat`, `zoneinfo`). Options du format dans le paramètre `options` (JSON), bloc du même nom dans `poad/sources/<nom>.yaml` :
  - `ics` : une ligne par VEVENT (`uid`, `summary`, `description`, `location`, `status`, `categories`, `url`, `geo` en Point GeoJSON, `dtstart`, `dtend`, `all_day`, `timezone`, `duration`, `rrule`, `rdate`, `exdate`, `recurrence_id`, `sequence`, `organizer`… `calendar`). Lignes dépliées, échappements, TZID résolu par `zoneinfo` (noms IANA, noms Windows d'Outlook, X-LIC-LOCATION, sinon le VTIMEZONE du fichier), X-WR-TIMEZONE pour les heures flottantes ; une heure à fuseau sort en UTC (`…Z`), une date seule en `AAAA-MM-JJ`. La règle reste dans `rrule`. `expand: { until, from?, max? }` développe les répétitions dans la fenêtre (RRULE, RDATE, EXDATE ; RECURRENCE-ID remplace l'occurrence, CANCELLED la retire), une ligne par occurrence avec `instance` ; BYWEEKNO et SECONDLY ne sont pas développés (ligne gardée, problème compté).
  - `xlsx`, `ods` : `sheet` (nom ou position, 1 = la première ; défaut la première visible), `header` (numéro de ligne, `false` sans en-tête ; défaut : la première ligne d'au moins deux cellules, un titre au-dessus du tableau est sauté). Dates réelles (formats de nombre, systèmes 1900 et 1904, bogue du 29/02/1900), heures `HH:MM:SS`, valeur calculée des formules (une formule jamais calculée vaut `null`, avec un problème), chaînes partagées et texte riche, cellules fusionnées répétées, erreurs `#N/A` → `null`. Pas de `.xls`.
  - `xml` : `records` (chemin des enregistrements, `channel/item` ; `/a:feed/a:entry` ancré à la racine ; `*` permis), `namespaces` (`{ préfixe: uri }`). Un enregistrement devient un objet : attributs en `@nom`, enfants répétés en liste, texte seul comme valeur, texte mêlé d'enfants en `#text` ; préfixes du document gardés (`dc:creator`). RSS, RDF et Atom sont reconnus seuls ; en échantillon, un chemin est deviné (`details.candidates`).
  - `kml`, `kmz` : une ligne par Placemark (`id`, `name`, `description`, `folder`, `style`, `when`, `begin`, `end`, `geometry`, puis ExtendedData) ; `gpx` : une ligne par `wpt`, `rte`, `trk` (`kinds` pour filtrer), géométrie Point, LineString ou MultiLineString. Géométries GeoJSON en 2 dimensions, prêtes pour `transform: geojson`.
  - Fichiers piégés : DOCTYPE refusé dans tout XML (ni XXE ni expansion d'entités, expat sans DTD) ; archives zip (XLSX, ODS, KMZ) bornées à 10 000 entrées, 1 Gio décompressé par entrée, 4 Gio en tout, compression 200 fois au plus (mesurée en lisant, pas seulement annoncée), entrée chiffrée refusée. Une archive lue à une adresse ou dans un fichier envoyé est copiée sur le disque de l'étape (zip demande un accès direct), puis retirée.
  - Mesuré : XLSX de 300 000 lignes (6,7 Mo) en 4,8 s, 48 Mio de mémoire au plus.
- Échantillon (`sample`, 1.3.0) : `sample: N` (1 à 1000) rend `{ sample: { format, rows, fields, complete, details, options } }` en sortie d'étape, sans fichier ni chargement (`load` ignoré, `columns` facultatif) : les N premières lignes telles que lues (valeurs de plus de 2 000 caractères tronquées), leurs champs, ce que le lecteur a trouvé (`details` : feuilles, ligne d'en-tête, chemins candidats…) et `options`, les options à écrire dans la déclaration. Borné à 512 Kio et 30 s. La garde des adresses s'applique comme en lecture. meta s'en sert pour l'aperçu des nouveaux formats.
- gzip : reconnu à ses deux premiers octets, quelle que soit l'origine, et décompressé à la volée.
- Taille : sans `load`, `rows.jsonl` a à peu près la taille des colonnes gardées ; au-delà de 50 Mo (taille par défaut d'un fichier d'étape), un avertissement est écrit au journal et le dépôt peut être refusé.

**gdal** (1.0.0)

Image officielle `ghcr.io/osgeo/gdal:ubuntu-small-3.13.3`, épinglée par son digest d'index (multi-architecture : amd64 et arm64 ; 620 Mo sur le disque, 159 Mo compressés). Rien n'est construit ni publié par poad : `run.py` et `gdalstep/` sont montés comme les autres scripts. L'image contient Python 3 (bibliothèque standard seulement) et les pilotes PostgreSQL/PostGIS, GeoPackage, FlatGeobuf, Shapefile, GeoJSON, CSV, KML, GTiff et COG ; **pas Parquet** (libarrow n'est que dans `ubuntu-full`, plus de 1,5 Go) : pas de GeoParquet.

- `operation` : `convert` (ogr2ogr), `raster` (gdalwarp si reprojection, emprise ou résolution, puis gdal_translate) ou `info` (ogrinfo / gdalinfo `-json`, résumé). Source : `input` (`<étape>/<fichier>` sous `/files/in`), `url` ou `source_table` (`schéma.table`, credential `project-db`). Destination de `convert` : fichier d'étape (`format`, `output`) ou table (`table`, `mode` : `create`, `overwrite`, `append`). Options : `layer`, `inner_path`, `where`, `select`, `s_srs`, `t_srs`, `geometry_type`, `make_valid`, `explode_collections`, `encoding`, `bbox`, `bbox_srs`, `raster_format`, `resolution`, `resampling`, `compression`, `info_kind`, `max_input_mb`, `max_seconds`.
- Une étape suivante lit le résultat sans `output.` : `{{ steps.decrire.info.layers[0].features }}`, `{{ steps.exporter.file }}`, `{{ steps.importer.features }}`.
- Aucune commande libre : chaque paramètre est validé, puis devient un argument d'une liste passée à l'outil sans shell. SRS : `autorité:code` seulement (ni WKT ni chaîne PROJ, qui peut nommer une grille). `where` : colonnes, nombres, `'textes'`, comparaisons, AND / OR / NOT, IN, IS NULL, LIKE, BETWEEN, parenthèses ; ni fonction, ni sous-requête, ni point-virgule, ni commentaire (avec une source PostGIS ou GeoPackage, GDAL passe ce texte à la base). Tables : `schéma.table` en minuscules, schémas système de poad refusés (lecture et écriture). Couche, colonnes : ni `-` au début, ni `/vsi…`, ni `PG:`. Tout est validé avant le téléchargement.
- **Pas de mode `sql`** (`ogr2ogr -sql`) : le dialecte SQLite donne `VirtualOGR` et `ogr_datasource_load_layers()`, et le dialecte OGRSQL accepte une jointure vers une autre source (`LEFT JOIN 'fichier'.couche`) : une requête pourrait ouvrir n'importe quel fichier du conteneur, une adresse ou `PG:` avec les identifiants de l'étape. Le rendre sûr demanderait d'analyser le SQL ; `where`, `select`, `bbox` et une étape `postgres` couvrent les besoins.
- Réseau : GDAL ne télécharge rien. Une `url` est téléchargée par l'étape avec la garde des adresses de source-read (et `*.poad.io` refusé : un autre projet se lit par son API, avec http-request et un credential), redirections revérifiées, connexion à l'adresse vérifiée ; GDAL lit le fichier local. Pour GDAL : `CPL_VSIL_CURL_ALLOWED_EXTENSIONS` impossible, mandataire HTTP mort (`127.0.0.1:9`), `PROJ_NETWORK=OFF`, `GDAL_SKIP` (VRT, OGR_VRT, GTI, Zarr, GPSBabel, WMS, WFS, OAPIF, GML, SQLite…), lecture limitée aux pilotes de fichiers permis (`-if`). L'environnement de GDAL est reconstruit : rien d'hérité de l'étape, les variables `PG*` seulement quand l'outil parle à la base.
- Base : credential `project-db` (ou `project-db:<rôle>`) ; la source `PG:` est vide, libpq lit `PGHOST`, `PGPASSWORD`… : aucun secret dans la ligne de commande journalisée. PostGIS est vérifié avant d'écrire. Chargement en une transaction (`-gt unlimited`) : un échec ou un délai dépassé laisse la table telle qu'avant, même en `overwrite`. `geometry_type: auto` promeut en multi les lignes et polygones vers PostGIS (un Shapefile « Polygon » mêle polygones et multipolygones). Pas de schéma `ogr_system_tables` (`OGR_PG_ENABLE_METADATA=NO`).
- ZIP lu en place (`/vsizip/`) après inspection du répertoire central (10 000 entrées, 4 Gio décompressés, taux 200 au plus, entrée chiffrée refusée) ; le seul jeu de données de l'archive, sinon `inner_path` ; une entrée de chemin piégé (`..`, absolu, `\`, caractère de contrôle) n'est jamais choisie (1.2.3). gzip lu par `/vsigzip/`. Pas de 7z ni de ZIP dans un ZIP.
- Bornes : `max_input_mb` (512 par défaut, 4096 au plus) arrête le téléchargement ; `max_seconds` (1800, 3600 au plus) tue le groupe de processus de GDAL ; un fichier écrit est borné par `RLIMIT_FSIZE` (place libre du disque de travail) ; un fichier d'étape produit fait 64 Mio au plus (règle de l'exécuteur : au-delà, échec clair, écrire dans une table). Le dossier de travail est retiré à la fin. Mémoire de la fiche : 2 Gio (le `/work` en mémoire de l'exécuteur compte dedans).
- Journal : avancement et commande (chemins seulement) sur stdout, chaque ligne de GDAL sur stderr (warn), masquées (mot de passe, jeton, JWT, query string, valeur de `PGPASSWORD`) ; 300 lignes de GDAL au plus, les erreurs toujours, le reste compté. Résultat : `warnings: { count, examples }`.
- Pilotes lus : vecteur ESRI Shapefile, GPKG, GeoJSON, GeoJSONSeq, FlatGeobuf, CSV, KML, GPX, MapInfo, OpenFileGDB, DXF ; raster GTiff, PNG, JPEG, JP2OpenJPEG, AAIGrid, XYZ, EHdr, HFA, GPKG. Pas de GML (schémas et xlink téléchargés) ni de SQLite.
- `object` : un objet du Stockage, `<bucket>/<chemin>` (bucket du projet écrit tel quel, chemin calculable ; ou `poad-sources/<chemin>`), lu auprès de poad par `GET …/object` avec le jeton de l'étape, jamais par la sortie (gdal 1.1.1, flows 0.12.1+).
- `layer_mode` sans valeur par défaut (gdal 1.2.2) : la fiche ne lui donne plus `default: create` (le connecteur retient déjà create tout seul), car l'engine posait cette valeur même quand le paramètre ne s'affiche pas (destination table), et le connecteur la refusait : tout téléversement vers une table échouait. Pour les engines qui l'envoient encore, `layer_mode=create` est accepté sans effet avec une destination table ; overwrite ou append y restent refusés.
- Erreurs lisibles (gdal 1.2.1, `gdalstep/errors.py`) : le message rendu à poad ne contient ni chemin du conteneur (`/work/gdal-…`, `/files/…`, préfixes `/vsizip/`, `/vsicurl/`, `/vsigzip/`…), remplacé par le nom que l'utilisateur connaît (fichier `<étape>/<fichier>`, objet `<bucket>/<chemin>`, adresse sans query string), ni conseil de GDAL (« Changing the filename to… », « You may want to… », « Set … config option… »). Les erreurs courantes sont reformulées en français ; le résultat est `{ error: { message, code } }` avec un `code` stable : `archive` (archive illisible ou vide, refusée), `no_layer`, `layer_missing`, `format`, `crs`, `geometry`, `not_found`, `gdal` (le reste : message de GDAL nettoyé), `step` (refus du connecteur : paramètre, limite, réseau). Journal : `erreur code=<code> : <message>` (stderr, warn) ; le message brut de GDAL, chemins internes compris, sans query string ni secret, sur `[debug] gdal brut (code=<code>) : …` (stdout : relayé au niveau info tant que l'engine ne lit pas le marqueur `[debug]`).

**mediainfo** — provisoire

Aucune image publique épinglée et crédible ne contient `mediainfo` en ligne de commande. La fiche part donc de `alpine:3.20.3` et installe l'outil au démarrage (`apk add --no-cache mediainfo`). Conséquences : l'étape a besoin du réseau, tourne en root, démarre plus lentement, et la version de mediainfo n'est pas épinglée (celle du dépôt Alpine 3.20). À remplacer par une image dédiée, construite et épinglée, dès qu'elle existe.

Réseau (0.1.1) : toute lecture passe par la sortie gardée de l'engine (`HTTP_PROXY` / `HTTPS_PROXY`, aussi passés en minuscules à mediainfo et wget) ; sans elle, l'étape échoue avant de lire quoi que ce soit. Le téléchargement de repli est borné : 1 Gio (lu par `head -c`, jamais plus sur le disque), 30 s sans octet, 5 min en tout.

## Ajouter un connecteur

1. Créer `connectors/<id>/fiche.json`. L'`id` est le nom du dossier.
2. Choisir une image **épinglée** et vérifier qu'elle existe (`docker manifest inspect`).
3. Déclarer les paramètres, chacun avec sa variable `env`. Préfixer les variables par le nom du connecteur (`HTTP_URL`, `PG_SQL`) sauf quand l'outil lit lui-même une variable connue (`PGHOST`).
4. Si l'étape a besoin d'un identifiant, réutiliser un type de `credentials/` ou en ajouter un, puis associer ses champs à des variables dans `credential.env`.
5. Si l'image ne fait pas le travail seule, écrire `run.sh` et le déclarer dans `script`. Règles :
   - POSIX `sh`, pas de bashismes : le script doit passer `sh -n` et `shellcheck -s sh` ;
   - sourcer `/poad/poad-step.sh`, et toujours finir par `poad_output`, `poad_output_file` ou `poad_fail` ;
   - ne jamais construire une commande avec une valeur reçue (`eval`, `sh -c "… $VAR"`) : passer les valeurs en arguments entre guillemets, par un fichier ou par l'entrée standard ;
   - valider ce qui vient de l'utilisateur (schéma d'URL, nombres, noms de fichiers) et échouer avec un message lisible ;
   - ne pas écrire de secret dans le journal.

   Quand le travail ne se fait pas proprement en shell (lire du JSON ou du CSV en flux…), le script peut être en Python : `run.py`, déclaré dans `script`, lancé par `"command": ["python3", "-I", "-u", "/poad/run.sh"]` sur une image Python officielle épinglée. Bibliothèque standard seulement (pas de `pip install`). Le validateur vérifie sa syntaxe avec `python3` au lieu de `sh -n`. L'image n'ayant ni `curl` ni `poad-step.sh` utilisable, le script parle lui-même le contrat d'exécution (`POST …/result`, fichiers dans `$POAD_FILES_OUT`) : voir `connectors/source-read/run.py`.
6. Lister les clés du résultat dans `outputs`, fixer `resources` et `timeout`.
7. `bun run validate && bun test`.

La CI (`.github/workflows/ci.yml`) rejoue `bun install`, `bun run validate` et `bun test` à chaque push et pull request.
