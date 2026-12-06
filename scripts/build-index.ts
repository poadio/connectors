// Produit dist/catalog.json : tout le catalogue en un seul fichier.
//
//   bun run scripts/build-index.ts
//
// La sortie est déterministe : catégories triées par `order`, types
// d'identifiants par `type`, connecteurs par `id` puis par version, aucun
// horodatage. Deux constructions du même dépôt (et du même catalogue publié
// précédent) donnent le même fichier, à l'octet près.
//
// Toutes les majeures sont gardées : les entrées du catalogue publié précédent
// dont la majeure n'existe plus dans les sources sont reprises (versions.ts),
// et une fiche modifiée de façon incompatible sans montée de majeure est
// refusée. Le catalogue publié précédent : POAD_CONNECTORS_PREVIOUS (fichier,
// ou « none »), sinon la branche publication sur GitHub.

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { validateCatalog, type CatalogError, type JsonObject } from "./validate.ts";
import { carriedEntries, compatibilityErrors, loadPrevious, sortConnectors } from "./versions.ts";

export interface CatalogIndex {
  version: 1;
  /** Schéma du catalogue publié (le `schema` du permalink de poad). */
  schema_version: 1;
  categories: JsonObject[];
  credentials: JsonObject[];
  /** Fiches, avec `scriptContent` quand la fiche déclare un script, et `modulesContent` (chemin → contenu) pour ses modules. */
  connectors: JsonObject[];
  /** Fichiers communs montés dans chaque conteneur (nom → contenu). */
  lib: Record<string, string>;
}

export class InvalidCatalogError extends Error {
  constructor(readonly errors: CatalogError[]) {
    super(`catalogue invalide : ${errors.length} erreur(s)`);
  }
}

const byText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

/**
 * Construit l'index du catalogue situé dans `dir`. Lève InvalidCatalogError s'il est invalide ou s'il casse une
 * majeure publiée. `previous` : les connecteurs du catalogue publié précédent (null : aucun).
 */
export function buildCatalog(dir: string, previous: JsonObject[] | null = null): CatalogIndex {
  const { errors, catalog } = validateCatalog(dir);
  if (previous) errors.push(...compatibilityErrors(catalog.connectors, previous));
  if (errors.length > 0) throw new InvalidCatalogError(errors);
  const fromSources = catalog.connectors.map(({ fiche, scriptContent, modulesContent }) =>
    scriptContent === undefined ? { ...fiche } : { ...fiche, scriptContent, ...(modulesContent ? { modulesContent: Object.fromEntries(Object.entries(modulesContent).sort(([a], [b]) => byText(a, b))) } : {}) },
  );
  const carried = previous ? carriedEntries(fromSources, previous) : [];
  return {
    version: 1,
    schema_version: 1,
    categories: [...catalog.categories].sort((a, b) => Number(a.order) - Number(b.order)),
    credentials: [...catalog.credentials].sort((a, b) => byText(String(a.type), String(b.type))),
    connectors: sortConnectors([...fromSources, ...carried]),
    lib: { "poad-step.sh": readFileSync(join(dir, "lib", "poad-step.sh"), "utf8") },
  };
}

if (import.meta.main) {
  const root = resolve(import.meta.dir, "..");
  let previous: JsonObject[] | null;
  try {
    previous = await loadPrevious();
  } catch (cause) {
    console.error(`catalogue publié précédent illisible : ${cause instanceof Error ? cause.message : cause}`);
    console.error("hors ligne : POAD_CONNECTORS_PREVIOUS=<fichier> (un catalog.json publié) ou POAD_CONNECTORS_PREVIOUS=none");
    process.exit(1);
  }
  try {
    const index = buildCatalog(root, previous);
    mkdirSync(join(root, "dist"), { recursive: true });
    writeFileSync(join(root, "dist", "catalog.json"), `${JSON.stringify(index, null, 2)}\n`);
    const kept = index.connectors.length - new Set(index.connectors.map((c) => c.id)).size;
    console.log(`dist/catalog.json écrit : ${index.connectors.length} connecteur(s)${kept > 0 ? `, dont ${kept} ancienne(s) majeure(s) gardée(s)` : ""}.`);
  } catch (cause) {
    if (!(cause instanceof InvalidCatalogError)) throw cause;
    for (const error of cause.errors) console.error(`${error.file}: ${error.message}`);
    console.error(`\n${cause.message}`);
    process.exit(1);
  }
}
