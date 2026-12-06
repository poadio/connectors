// Versions du catalogue publié : toutes les majeures gardées, compatibilité dans une majeure.
//
// Le catalogue publié (branche `publication`, `<commit>/catalog.json`) garde toutes les majeures d'un connecteur :
// une étape de flow nomme `id@x.y.z` et le moteur prend la plus récente version de la même majeure. Les sources
// n'ont qu'une fiche par connecteur ; la construction reprend donc du catalogue publié précédent les entrées dont
// la majeure n'existe plus dans les sources.
//
// Dans une même majeure, une fiche ne doit rien casser par rapport à la dernière publication : paramètre retiré,
// type de paramètre changé, paramètre obligatoire ajouté (ou devenu obligatoire) sans défaut, version qui recule.
// Une telle fiche doit monter de majeure.

import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import type { CatalogError, JsonObject } from "./validate.ts";

export const PUBLICATION_RAW = "https://raw.githubusercontent.com/poadio/connectors/publication";

type Semver = [number, number, number];

export function semver(value: unknown): Semver | undefined {
  const match = typeof value === "string" ? /^(\d+)\.(\d+)\.(\d+)$/.exec(value) : null;
  return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : undefined;
}

export function compareSemver(a: Semver, b: Semver): number {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

const isObject = (value: unknown): value is JsonObject => typeof value === "object" && value !== null && !Array.isArray(value);
const absent = (value: unknown) => value === undefined || value === null || value === "";

/** La dernière entrée publiée de chaque (id, majeure). */
function latestByMajor(connectors: JsonObject[]): Map<string, JsonObject> {
  const out = new Map<string, JsonObject>();
  for (const connector of connectors) {
    const version = semver(connector.version);
    if (!version || typeof connector.id !== "string") continue;
    const key = `${connector.id}@${version[0]}`;
    const best = out.get(key);
    if (!best || compareSemver(version, semver(best.version)!) > 0) out.set(key, connector);
  }
  return out;
}

const parametersOf = (fiche: JsonObject): JsonObject[] => (Array.isArray(fiche.parameters) ? fiche.parameters.filter(isObject) : []);

/**
 * Refus d'une fiche modifiée de façon incompatible sans montée de majeure, par rapport à la dernière publication de
 * la même majeure. `sources` : les fiches des sources ; `published` : les connecteurs du catalogue publié précédent.
 */
export function compatibilityErrors(sources: { dir: string; fiche: JsonObject }[], published: JsonObject[]): CatalogError[] {
  const errors: CatalogError[] = [];
  const previous = latestByMajor(published);
  for (const { dir, fiche } of sources) {
    const version = semver(fiche.version);
    if (!version) continue;
    const file = `connectors/${dir}/fiche.json`;
    const before = previous.get(`${String(fiche.id)}@${version[0]}`);
    if (!before) continue;
    const label = `${String(fiche.id)} ${String(fiche.version)} (publié : ${String(before.version)})`;
    const bump = `montez la majeure (${version[0] + 1}.0.0) : les étapes existantes en ${version[0]}.x continueront d'utiliser l'ancienne fiche`;
    if (compareSemver(version, semver(before.version)!) < 0) {
      errors.push({ file, message: `${label} : la version recule par rapport à la dernière publication` });
      continue;
    }
    const old = new Map(parametersOf(before).map((parameter) => [String(parameter.key), parameter]));
    const now = new Map(parametersOf(fiche).map((parameter) => [String(parameter.key), parameter]));
    for (const [key, parameter] of old) {
      const current = now.get(key);
      if (!current) {
        errors.push({ file, message: `${label} : le paramètre « ${key} » est retiré ; ${bump}` });
        continue;
      }
      if (current.type !== parameter.type) {
        errors.push({ file, message: `${label} : le paramètre « ${key} » change de type (${String(parameter.type)} → ${String(current.type)}) ; ${bump}` });
      }
      if (current.required === true && parameter.required !== true && absent(current.default)) {
        errors.push({ file, message: `${label} : le paramètre « ${key} » devient obligatoire sans défaut ; ${bump}` });
      }
    }
    for (const [key, parameter] of now) {
      if (!old.has(key) && parameter.required === true && absent(parameter.default)) {
        errors.push({ file, message: `${label} : le paramètre obligatoire « ${key} » est ajouté sans défaut ; ${bump}` });
      }
    }
  }
  return errors;
}

/**
 * Les entrées du catalogue publié précédent dont la majeure n'existe plus dans les sources : elles restent dans le
 * nouveau catalogue, telles quelles (fiche, script, modules).
 */
export function carriedEntries(sources: JsonObject[], published: JsonObject[]): JsonObject[] {
  const inSources = new Set(sources.map((fiche) => `${String(fiche.id)}@${semver(fiche.version)?.[0]}`));
  return [...latestByMajor(published).entries()].filter(([key]) => !inSources.has(key)).map(([, entry]) => entry);
}

/** Tri des connecteurs : par id, puis par version croissante. */
export function sortConnectors(connectors: JsonObject[]): JsonObject[] {
  const byText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);
  return [...connectors].sort((a, b) => byText(String(a.id), String(b.id)) || compareSemver(semver(a.version) ?? [0, 0, 0], semver(b.version) ?? [0, 0, 0]));
}

export const sha256 = (text: string) => createHash("sha256").update(text).digest("hex");

/** Un catalogue publié lu : la liste de ses connecteurs. */
export function publishedConnectors(raw: unknown): JsonObject[] {
  if (!isObject(raw) || !Array.isArray(raw.connectors)) throw new Error("le catalogue publié précédent n'a pas de liste « connectors »");
  return raw.connectors.filter(isObject);
}

/**
 * Le catalogue publié précédent :
 *   POAD_CONNECTORS_PREVIOUS=<fichier>  ce fichier (CI : tiré de la branche publication ; tests ; hors ligne) ;
 *   POAD_CONNECTORS_PREVIOUS=none       aucun (première publication, ou essai local sans réseau) ;
 *   sinon                               latest.json puis <commit>/catalog.json de la branche publication, sha256 vérifié.
 * Rend null quand rien n'a encore été publié.
 */
export async function loadPrevious(setting = process.env.POAD_CONNECTORS_PREVIOUS ?? ""): Promise<JsonObject[] | null> {
  if (setting === "none") return null;
  if (setting) {
    if (!existsSync(setting)) throw new Error(`POAD_CONNECTORS_PREVIOUS : fichier introuvable (${setting})`);
    return publishedConnectors(JSON.parse(readFileSync(setting, "utf8")));
  }
  const latestResponse = await fetch(`${PUBLICATION_RAW}/latest.json`, { signal: AbortSignal.timeout(30_000) });
  if (latestResponse.status === 404) return null;
  if (!latestResponse.ok) throw new Error(`latest.json : réponse ${latestResponse.status}`);
  const latest = (await latestResponse.json()) as { commit?: unknown; sha256?: unknown };
  if (typeof latest.commit !== "string" || !/^[0-9a-f]{7,40}$/.test(latest.commit)) throw new Error("latest.json : commit illisible");
  const response = await fetch(`${PUBLICATION_RAW}/${latest.commit}/catalog.json`, { signal: AbortSignal.timeout(60_000) });
  if (!response.ok) throw new Error(`${latest.commit}/catalog.json : réponse ${response.status}`);
  const body = await response.text();
  if (typeof latest.sha256 === "string" && sha256(body) !== latest.sha256) throw new Error(`${latest.commit}/catalog.json : sha256 différent de latest.json`);
  return publishedConnectors(JSON.parse(body));
}
