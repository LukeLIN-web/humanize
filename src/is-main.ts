import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";

/** Whether node was started on this module. Node resolves symlinks in import.meta.url but not in argv[1]. */
export function isMain(moduleUrl: string): boolean {
  const started = process.argv[1];
  return started !== undefined && realpathSync(started) === fileURLToPath(moduleUrl);
}
