#!/bin/sh
# Connecteur postgres : exécute une requête SQL avec psql et rend { rows, row_count, truncated }.
#
# La connexion vient de l'identifiant (PGHOST, PGPORT, PGDATABASE, PGUSER,
# PGPASSWORD, PGSSLMODE), que psql lit lui-même.
#
# Le SQL de l'utilisateur ne passe JAMAIS par l'interpréteur de psql : psql le
# lit dans l'environnement (\getenv), le reçoit comme une chaîne littérale
# (:'poad_sql') et l'envoie tel quel au serveur par \gexec. Les méta-commandes
# (\! cmd, \o |cmd, \g |cmd, \copy ... program) qu'il contiendrait ne sont donc
# jamais exécutées : le serveur y voit une erreur de syntaxe. Il n'apparaît pas
# non plus dans une ligne de commande. (psql >= 15 pour \getenv.)
#
# Mode « rows » (défaut) : la requête est enveloppée dans une CTE,
#     WITH poad_q AS ( <requête> ), poad_l AS (SELECT * FROM poad_q LIMIT n) SELECT json_agg(...)
# ce qui donne les lignes en JSON sans dépendre de jq. Limites :
#   - une seule instruction, qui rend des lignes : SELECT, VALUES, ou
#     INSERT / UPDATE / DELETE ... RETURNING ;
#   - pas de « WITH ... INSERT/UPDATE/DELETE » (PostgreSQL n'accepte une CTE
#     qui modifie des données qu'au premier niveau) ;
#   - un commentaire après le point-virgule final fait échouer l'enveloppe ;
#   - l'enveloppe ne fait pas de ce mode une frontière : la même identité peut
#     tout exécuter en mode « execute ». Le tout part en une seule requête au
#     serveur, donc dans une seule transaction implicite (tout ou rien) ;
#   - le résultat entier tient en mémoire : max_rows le borne.
# Mode « execute » : le script SQL est exécuté tel quel, dans une transaction
# (plusieurs instructions, DDL...), et ne rend aucune ligne.
set -eu

# shellcheck disable=SC1090,SC1091
. "${POAD_LIB:-/poad/poad-step.sh}"

tmp=$(mktemp -d "${POAD_WORKDIR:-/tmp}/pg.XXXXXX" 2>/dev/null) || tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

mode=${PG_MODE:-rows}
max_rows=${PG_MAX_ROWS:-1000}

if [ -z "${PG_SQL:-}" ]; then
  poad_fail "Le paramètre « sql » est obligatoire."
fi
case "$max_rows" in
  "" | *[!0-9]* | 0*) poad_fail "Le paramètre « max_rows » doit être un entier positif." ;;
esac
if [ "${#max_rows}" -gt 7 ]; then
  poad_fail "Le paramètre « max_rows » est trop grand."
fi
if [ -z "${PGHOST:-}" ]; then
  poad_fail "Identifiant PostgreSQL manquant : hôte non renseigné."
fi

# Un champ facultatif laissé vide ne doit pas masquer la valeur par défaut de psql.
[ -n "${PGPORT:-}" ] || unset PGPORT
[ -n "${PGSSLMODE:-}" ] || unset PGSSLMODE
PGCONNECT_TIMEOUT=${PGCONNECT_TIMEOUT:-15}
PGAPPNAME=poad-flow
export PGCONNECT_TIMEOUT PGAPPNAME

# Rend le message d'erreur de psql sans le préfixe « psql:fichier:ligne: ».
psql_error() {
  sed -e 's/^psql:[^ ]*: //' "$tmp/err" | head -n 5
}

# En tête de chaque script : arrêt à la première erreur, SQL lu dans l'environnement.
preamble() {
  printf '\\set ON_ERROR_STOP 1\n\\getenv poad_sql PG_SQL\n'
}

case "$mode" in
  rows)
    {
      preamble
      # L'enveloppe est construite par le serveur (format %s), la requête y entre
      # sans ses blancs ni points-virgules finals ; \gexec l'exécute.
      printf "SELECT format(\$poad\$WITH poad_q AS (\n%%s\n),\n"
      printf 'poad_l AS (SELECT * FROM poad_q LIMIT %s)\n' "$max_rows"
      printf 'SELECT json_build_object(\n'
      printf "  'rows', coalesce((SELECT json_agg(poad_l) FROM poad_l), '[]'::json),\n"
      printf "  'row_count', (SELECT count(*) FROM poad_l),\n"
      printf "  'truncated', (SELECT count(*) FROM poad_q) > %s\n" "$max_rows"
      printf ")::text\$poad\$, regexp_replace(:'poad_sql', '[[:space:];]*$', '')) \\gexec\n"
    } >"$tmp/query.sql"
    if ! psql -X -q -At -f "$tmp/query.sql" >"$tmp/out.json" 2>"$tmp/err"; then
      poad_fail "La requête a échoué : $(psql_error)"
    fi
    if [ ! -s "$tmp/out.json" ]; then
      poad_fail "La requête n'a rien rendu."
    fi
    ;;
  execute)
    {
      preamble
      printf "SELECT :'poad_sql' \\gexec\n"
    } >"$tmp/query.sql"
    if ! psql -X -q -1 -f "$tmp/query.sql" >/dev/null 2>"$tmp/err"; then
      poad_fail "Le script SQL a échoué : $(psql_error)"
    fi
    printf '{"rows":[],"row_count":0,"truncated":false}' >"$tmp/out.json"
    ;;
  *)
    poad_fail "Mode inconnu : « $mode »."
    ;;
esac

poad_output_file "$tmp/out.json"
