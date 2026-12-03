// Le vrai service de sortie de poad (poad-egress, Go), construit depuis le dépôt infra voisin : la garde des
// adresses n'est plus dans les connecteurs, elle est là. POAD_INFRA_DIR, sinon ../infra-egress puis ../infra.
// Essais ignorés sans go ni dépôt infra.
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import { existsSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const candidates = [process.env.POAD_INFRA_DIR, join(import.meta.dir, "..", "..", "infra-egress"), join(import.meta.dir, "..", "..", "infra")].filter(Boolean) as string[];
const filesDir = candidates.map((d) => join(d, "engine", "files")).find((d) => existsSync(join(d, "cmd", "poad-egress")));
export const hasEgress = !!filesDir && spawnSync("go", ["version"]).status === 0;

export type Egress = { url: string; lines: string[]; stop: () => void };

/** Lance poad-egress sur un port libre ; allowHosts : hôtes internes permis (essais seulement, le serveur local) */
export async function startEgress(allowHosts: string[] = []): Promise<Egress> {
  const bin = join(mkdtempSync(join(tmpdir(), "poad-egress-")), "poad-egress");
  const built = spawnSync("go", ["build", "-o", bin, "./cmd/poad-egress"], { cwd: filesDir! });
  if (built.status !== 0) throw new Error(built.stderr.toString());
  const s = Bun.listen({ hostname: "127.0.0.1", port: 0, socket: { data() {} } });
  const port = s.port;
  s.stop(true);
  const lines: string[] = [];
  const child: ChildProcess = spawn(bin, [], { env: { POAD_EGRESS_ADDR: `127.0.0.1:${port}`, POAD_EGRESS_META_SOCKET: "/nonexistent", POAD_EGRESS_TEST_ALLOW_INTERNAL_HOSTS: allowHosts.join(",") }, stdio: ["ignore", "pipe", "inherit"] });
  child.stdout!.on("data", (d) => lines.push(...String(d).split("\n").filter(Boolean)));
  for (let i = 0; i < 50; i++) {
    try {
      if ((await fetch(`http://127.0.0.1:${port}/v1/health`)).ok) break;
    } catch {}
    await Bun.sleep(100);
  }
  return { url: `http://127.0.0.1:${port}`, lines, stop: () => child.kill() };
}
