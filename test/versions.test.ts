// Versions du catalogue publié : majeures gardées, compatibilité dans une majeure, catalogue précédent lu d'un fichier.

import { afterAll, describe, expect, test } from "bun:test";
import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { buildCatalog, InvalidCatalogError } from "../scripts/build-index.ts";
import { carriedEntries, compatibilityErrors, loadPrevious, sortConnectors } from "../scripts/versions.ts";
import type { JsonObject } from "../scripts/validate.ts";

const ROOT = resolve(import.meta.dir, "..");
const scratch = mkdtempSync(join(tmpdir(), "poad-connectors-versions-"));
afterAll(() => rmSync(scratch, { recursive: true, force: true }));

const fiche = (version: string, parameters: JsonObject[]): JsonObject => ({ id: "demo", version, parameters });
const text = (key: string, extra: JsonObject = {}): JsonObject => ({ key, type: "text", env: key.toUpperCase(), ...extra });
const errorsFor = (now: JsonObject, before: JsonObject) => compatibilityErrors([{ dir: "demo", fiche: now }], [before]).map((e) => e.message);

describe("compatibilité dans une majeure", () => {
  test("paramètre facultatif ajouté, libellé changé : accepté", () => {
    expect(errorsFor(fiche("1.1.0", [text("url", { label: "Adresse" }), text("extra")]), fiche("1.0.0", [text("url")]))).toEqual([]);
  });
  test("paramètre retiré : refusé", () => {
    expect(errorsFor(fiche("1.1.0", []), fiche("1.0.0", [text("url")]))[0]).toContain("« url » est retiré");
  });
  test("type changé : refusé", () => {
    expect(errorsFor(fiche("1.1.0", [{ ...text("n"), type: "number" }]), fiche("1.0.0", [text("n")]))[0]).toContain("change de type (text → number)");
  });
  test("obligatoire ajouté sans défaut : refusé ; avec défaut : accepté", () => {
    expect(errorsFor(fiche("1.1.0", [text("url"), text("mode", { required: true })]), fiche("1.0.0", [text("url")]))[0]).toContain("obligatoire « mode » est ajouté sans défaut");
    expect(errorsFor(fiche("1.1.0", [text("url"), text("mode", { required: true, default: "a" })]), fiche("1.0.0", [text("url")]))).toEqual([]);
  });
  test("devenu obligatoire sans défaut : refusé", () => {
    expect(errorsFor(fiche("1.1.0", [text("url", { required: true })]), fiche("1.0.0", [text("url")]))[0]).toContain("devient obligatoire");
  });
  test("version qui recule : refusée", () => {
    expect(errorsFor(fiche("1.0.0", [text("url")]), fiche("1.2.0", [text("url")]))[0]).toContain("recule");
  });
  test("nouvelle majeure : tout est permis", () => {
    expect(errorsFor(fiche("2.0.0", [{ ...text("url"), type: "number" }]), fiche("1.0.0", [text("url"), text("x")]))).toEqual([]);
  });
  test("comparée à la dernière version publiée de la majeure", () => {
    const published = [fiche("1.0.0", [text("url")]), fiche("1.1.0", [text("url"), text("extra")])];
    expect(compatibilityErrors([{ dir: "demo", fiche: fiche("1.2.0", [text("url")]) }], published).map((e) => e.message)[0]).toContain("« extra » est retiré");
  });
});

describe("majeures gardées", () => {
  test("une majeure absente des sources est reprise, celle des sources remplace la publiée", () => {
    const published = [fiche("1.3.0", [text("url")]), fiche("2.0.0", [text("url")]), { id: "autre", version: "1.0.0", parameters: [] }];
    const carried = carriedEntries([fiche("2.1.0", [text("url")]), { id: "autre", version: "1.0.1", parameters: [] }], published);
    expect(carried.map((c) => `${c.id}@${c.version}`)).toEqual(["demo@1.3.0"]);
    expect(sortConnectors([fiche("2.1.0", []), ...carried, fiche("10.0.0", [])]).map((c) => c.version)).toEqual(["1.3.0", "2.1.0", "10.0.0"]);
  });

  test("construction réelle : schema_version 1 ; une ancienne majeure publiée reste dans dist", () => {
    const fresh = buildCatalog(ROOT);
    expect(fresh.schema_version).toBe(1);
    const http = fresh.connectors.find((c) => c.id === "http-request")!;
    const oldMajor = { ...http, version: "0.9.0", name: "Requête HTTP (ancienne)" };
    const built = buildCatalog(ROOT, [...fresh.connectors, oldMajor]);
    expect(built.connectors.filter((c) => c.id === "http-request").map((c) => c.version)).toEqual(["0.9.0", String(http.version)]);
    // Sans changement : reconstruit à l'identique de la publication précédente
    expect(JSON.stringify(buildCatalog(ROOT, fresh.connectors))).toBe(JSON.stringify(fresh));
  });

  test("construction réelle : une fiche qui casse sa majeure publiée est refusée", () => {
    const fresh = buildCatalog(ROOT);
    const http = fresh.connectors.find((c) => c.id === "http-request")!;
    const published = fresh.connectors.map((c) => (c.id === "http-request" ? { ...http, parameters: [...(http.parameters as JsonObject[]), text("disparu")] } : c));
    try {
      buildCatalog(ROOT, published);
      throw new Error("aurait dû être refusé");
    } catch (cause) {
      expect(cause).toBeInstanceOf(InvalidCatalogError);
      expect((cause as InvalidCatalogError).errors[0]).toMatchObject({ file: "connectors/http-request/fiche.json" });
      expect((cause as InvalidCatalogError).errors[0]!.message).toContain("« disparu » est retiré");
    }
  });
});

describe("catalogue publié précédent", () => {
  test("lu d'un fichier (POAD_CONNECTORS_PREVIOUS), ou aucun (none)", async () => {
    const file = join(scratch, "previous.json");
    writeFileSync(file, JSON.stringify({ version: 1, connectors: [fiche("1.0.0", [])] }));
    expect((await loadPrevious(file))?.map((c) => c.version)).toEqual(["1.0.0"]);
    expect(await loadPrevious("none")).toBeNull();
    await expect(loadPrevious(join(scratch, "absent.json"))).rejects.toThrow("introuvable");
  });

  test("le script de construction prend le fichier donné", async () => {
    const dir = join(scratch, "repo");
    cpSync(ROOT, dir, { recursive: true, filter: (p) => !p.includes("node_modules") && !p.includes(".git") && !p.includes("/dist") });
    const fresh = buildCatalog(ROOT);
    const http = fresh.connectors.find((c) => c.id === "http-request")!;
    const file = join(scratch, "prev-build.json");
    writeFileSync(file, JSON.stringify({ ...fresh, connectors: [...fresh.connectors, { ...http, version: "0.5.0" }] }));
    const run = Bun.spawnSync(["bun", "run", join(dir, "scripts", "build-index.ts")], { env: { ...process.env, POAD_CONNECTORS_PREVIOUS: file }, cwd: dir });
    expect(run.exitCode).toBe(0);
    const out = JSON.parse(readFileSync(join(dir, "dist", "catalog.json"), "utf8"));
    expect(out.schema_version).toBe(1);
    expect(out.connectors.filter((c: JsonObject) => c.id === "http-request").length).toBe(2);
  });
});
