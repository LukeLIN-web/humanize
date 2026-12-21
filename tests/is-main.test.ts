import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, symlinkSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { expect, it } from "vitest";

const root = new URL("..", import.meta.url).pathname;
const tsxCli = join(root, "node_modules/tsx/dist/cli.mjs");
const initialize = JSON.stringify({
  jsonrpc: "2.0",
  id: 1,
  method: "initialize",
  params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "test", version: "0" } }
});

it("answers when it is started through a symlinked checkout", () => {
  const held = mkdtempSync(join(tmpdir(), "humanize2-"));
  try {
    symlinkSync(root, join(held, "linked"));
    const run = spawnSync(process.execPath, [tsxCli, join(held, "linked/src/index.ts")], {
      input: `${initialize}\n`,
      encoding: "utf8",
      timeout: 20_000
    });
    expect(run.stdout).toContain('"serverInfo"');
  } finally {
    rmSync(held, { recursive: true });
  }
}, 30_000);
