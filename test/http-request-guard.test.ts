// http-request : plus de garde à lui ; il sort par le service de sortie de poad (proxy), et appelle une connexion
// nommée par elle (HTTP_CONNECTION). curl et sh de la machine, le vrai poad-egress (support-egress).
import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { join } from "node:path";
import { hasEgress, startEgress, type Egress } from "./support-egress";

const ROOT = join(import.meta.dir, "..");
const RUN = join(ROOT, "connectors", "http-request", "run.sh");
const hasCurl = !!Bun.which("curl");

const run = (env: Record<string, string>) => {
  const r = Bun.spawnSync(["sh", RUN], { env: { PATH: process.env.PATH ?? "", POAD_LIB: join(ROOT, "lib", "poad-step.sh"), ...env } });
  return r.stdout.toString() + r.stderr.toString();
};

let egress: Egress;
beforeAll(async () => {
  if (hasEgress) egress = await startEgress();
});
afterAll(() => egress?.stop());

describe.skipIf(!hasCurl)("http-request : sortie", () => {
  test("public_only sans sortie gardée : refusé", () => {
    expect(run({ HTTP_URL: "https://exemple.org/", HTTP_PUBLIC_ONLY: "true" })).toContain("pas de sortie gardée");
  });
  test("connexion : url est un chemin, la sortie est exigée", () => {
    expect(run({ HTTP_URL: "https://exemple.org/", HTTP_CONNECTION: "sncf", POAD_EGRESS_URL: "http://127.0.0.1:1" })).toContain("un chemin qui commence par /");
    expect(run({ HTTP_URL: "/v1", HTTP_CONNECTION: "sncf" })).toContain("demande le service de sortie");
  });
  describe.skipIf(!hasEgress)("avec le vrai poad-egress", () => {
    test("adresse interne : refusée par la sortie (proxy)", () => {
      const out = run({ HTTP_URL: "http://169.254.169.254/latest/", HTTP_PROXY: egress.url, http_proxy: egress.url });
      expect(out).toContain("403");
      expect(out).toContain("egress_internal_address");
    });
    test("connexion : appelée par /v1/connections/<nom><chemin>, avec le jeton de l'étape", async () => {
      const out = run({ HTTP_URL: "/v1/gares?q=1", HTTP_CONNECTION: "sncf", POAD_EGRESS_URL: egress.url, POAD_EGRESS_TOKEN: "x.y.z" });
      expect(out).toContain("GET [sncf] /v1/gares");
      await Bun.sleep(150); // spawnSync a bloqué la lecture du journal de la sortie
      // Sans meta ici, la sortie ne lit pas la connexion : preuve que l'appel lui est arrivé, sous ce nom
      expect(egress.lines.some((l) => l.includes('"connection":"sncf"') && l.includes('"path":"/v1/gares"'))).toBe(true);
    });
  });
});
