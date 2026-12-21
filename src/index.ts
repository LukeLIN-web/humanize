#!/usr/bin/env node
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";

import { isMain } from "./is-main.js";
import { createHumanizeMcpServer } from "./server.js";

export async function main(): Promise<void> {
  const server = createHumanizeMcpServer();
  const transport = new StdioServerTransport();
  await server.connect(transport);
}

if (isMain(import.meta.url)) {
  main().catch((error: unknown) => {
    const message = error instanceof Error ? error.stack ?? error.message : String(error);
    console.error(message);
    process.exit(1);
  });
}
