// mediainfo (audit n°40) : sortie gardée obligatoire, téléchargement de repli borné. sh de la machine, faux wget et
// faux mediainfo dans le PATH (rien ne sort sur le réseau).
import { afterAll, describe, expect, test } from "bun:test";
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const ROOT = join(import.meta.dir, "..");
const RUN = join(ROOT, "connectors", "mediainfo", "run.sh");
const bin = mkdtempSync(join(tmpdir(), "mediainfo-bin-"));
afterAll(() => rmSync(bin, { recursive: true, force: true }));

const tool = (name: string, body: string) => {
  writeFileSync(join(bin, name), `#!/bin/sh\n${body}\n`);
  chmodSync(join(bin, name), 0o755);
};
// mediainfo : rien pour une adresse (force le téléchargement), « MPEG-4 » pour un fichier local
tool("mediainfo", 'for a; do t=$a; done; case "$t" in http*) exit 0 ;; *) printf "MPEG-4\\n" ;; esac');

const run = (env: Record<string, string>) => {
  const r = Bun.spawnSync(["sh", RUN], { env: { PATH: `${bin}:${process.env.PATH ?? ""}`, POAD_LIB: join(ROOT, "lib", "poad-step.sh"), MEDIA_URL: "https://exemple.org/film.mp4", ...env } });
  return r.stdout.toString() + r.stderr.toString();
};

describe("mediainfo : sortie et téléchargement", () => {
  test("sans HTTP_PROXY / HTTPS_PROXY : refusé avant toute lecture (jamais en direct)", () => {
    tool("wget", "echo WGET-APPELE >&2; exit 1");
    const out = run({});
    expect(out).toContain("Pas de sortie gardée");
    expect(out).not.toContain("WGET-APPELE");
  });
  test("proxy en majuscules : passé en minuscules à wget et à mediainfo", () => {
    tool("wget", `echo "proxy=$http_proxy|$https_proxy" >${join(bin, "seen")}; printf data`);
    const out = run({ HTTPS_PROXY: "http://egress:3128" });
    expect(require("node:fs").readFileSync(join(bin, "seen"), "utf8")).toContain("proxy=http://egress:3128|http://egress:3128");
    expect(out).toContain("format MPEG-4");
  });
  test("fichier sans fin : coupé à la limite, refusé « trop gros », jamais plus sur le disque", () => {
    // 2 Mio d'un flux infini : MAX_BYTES abaissé pour le test par une copie du script
    tool("wget", "yes aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
    const copy = join(bin, "run.sh");
    writeFileSync(copy, require("node:fs").readFileSync(RUN, "utf8").replace("MAX_BYTES=$((1024 * 1024 * 1024))", "MAX_BYTES=$((2 * 1024 * 1024))"));
    const r = Bun.spawnSync(["sh", copy], { env: { PATH: `${bin}:${process.env.PATH ?? ""}`, POAD_LIB: join(ROOT, "lib", "poad-step.sh"), MEDIA_URL: "https://exemple.org/x", HTTP_PROXY: "http://egress:3128" } });
    expect(r.stdout.toString() + r.stderr.toString()).toContain("Fichier trop gros : plus de 2 Mio");
  }, 20000);
  test("échec de wget : message de wget, pas de résultat", () => {
    tool("wget", "echo 'wget: server returned error: HTTP/1.1 403 Forbidden' >&2; exit 1");
    expect(run({ HTTP_PROXY: "http://egress:3128" })).toContain("Téléchargement impossible : wget: server returned error: HTTP/1.1 403 Forbidden");
  });
});
