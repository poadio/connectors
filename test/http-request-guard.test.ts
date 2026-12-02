// http-request (public_only) : garde des adresses de l'étape « télécharger » d'une source. Les fonctions de la
// garde sont tirées de run.sh et essayées dans le sh de la machine ; une vraie exécution dans l'image du
// connecteur (Docker) vérifie le refus de bout en bout.
import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const ROOT = join(import.meta.dir, "..");
const RUN = join(ROOT, "connectors", "http-request", "run.sh");
const text = readFileSync(RUN, "utf8");
const fn = (name: string) => {
  const start = text.indexOf(`${name}() {`);
  const end = text.indexOf("\n}\n", start);
  return text.slice(start, end + 3);
};
const FUNCS = [fn("ip_internal"), fn("host_internal")].join("\n");

const shTest = (body: string, env: Record<string, string> = {}) => {
  const r = Bun.spawnSync(["sh", "-c", `${FUNCS}\n${body}`], { env: { PATH: process.env.PATH ?? "", ...env } });
  return r.stdout.toString().trim();
};

describe("http-request : garde des adresses", () => {
  test("adresses : mêmes règles que meta et source-read (NAT64, ::ffff:, compatibles IPv4)", () => {
    const internal = ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "::", "fe80::1", "fd00::1", "::ffff:10.0.0.1", "::ffff:7f00:1", "64:ff9b::a00:1", "64:ff9b::7f00:1", "64:ff9b::10.0.0.1", "64:ff9b:1::34d3:40a5", "64:ff9b:0:0:1::34d3:40a5", "[::1]", "pas-une-ip", "1:2:3"];
    const pub = ["8.8.8.8", "52.211.64.165", "172.32.0.1", "2001:4860:4860::8888", "64:ff9b::34d3:40a5", "64:ff9b::12c8:8cee", "2a00:1450:4007:80f::200e"];
    const check = (list: string[]) => shTest(list.map((a) => `if ip_internal '${a}'; then echo i; else echo p; fi`).join("\n")).split("\n");
    expect(check(internal)).toEqual(internal.map(() => "i"));
    expect(check(pub)).toEqual(pub.map(() => "p"));
  });
  test("noms : sans point, localhost, .internal, .svc, l'hôte de l'engine", () => {
    const names = ["engine", "meta", "localhost", "api.localhost", "host.docker.internal", "x.svc.cluster.local", "foo.internal", "gw.poad.test", "Metadata.Google.Internal"];
    const out = shTest([...names, "ressources.data.sncf.com"].map((h) => `if host_internal '${h}'; then echo i; else echo p; fi`).join("\n"), { POAD_STEP_URL: "http://gw.poad.test:8000/flows/v1/steps/s" }).split("\n");
    expect(out.slice(0, -1)).toEqual(names.map(() => "i"));
    expect(out.at(-1)).toBe("p");
  });
});

const DOCKER = Bun.which("docker") && Bun.spawnSync(["docker", "image", "inspect", "curlimages/curl:8.11.1"]).exitCode === 0;
describe.skipIf(!DOCKER)("http-request dans son image : refus de bout en bout", () => {
  const run = (url: string) => {
    const r = Bun.spawnSync(
      ["docker", "run", "--rm", "-v", `${join(ROOT, "connectors", "http-request")}:/c:ro`, "-v", `${join(ROOT, "lib")}:/poad:ro`, "-e", "POAD_LIB=/poad/poad-step.sh", "-e", "POAD_STEP_URL=http://127.0.0.1:9/flows/v1/steps/s", "-e", "POAD_STEP_TOKEN=t", "-e", `HTTP_URL=${url}`, "-e", "HTTP_PUBLIC_ONLY=true", "-e", "HTTP_FOLLOW_REDIRECTS=true", "--entrypoint", "sh", "curlimages/curl:8.11.1", "/c/run.sh"],
      { env: { PATH: process.env.PATH ?? "" } },
    );
    return r.stdout.toString() + r.stderr.toString();
  };
  test("adresse interne, nom de l'engine, localhost : refusés avant toute requête", () => {
    for (const url of ["http://169.254.169.254/latest/meta-data", "http://engine:8000/meta/v1/x", "http://localhost/x", "http://[::1]/x", "http://[64:ff9b::a00:1]/x"]) expect(run(url)).toContain("Adresse interne refusée");
  });
});
