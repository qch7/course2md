import { afterEach, expect, it, vi } from "vitest";

import { client, type Job } from "@/api/client";

import { store } from "./jobs";
import { queryClient } from "./query";
import { loadConfig, options, resetSession, session } from "./session";

it("clears account data, query results and private options together", () => {
  session.user = { id: "a", username: "Alice", role: "admin", disabled: false };
  queryClient.setQueryData(["users"], ["Alice"]);
  options.agentChoices.secret = { provider: "private", model: "private" };
  options.outDir = "private-directory";
  store.jobs.set("a", { id: "a" } as Job);
  resetSession();
  expect(session.user).toBeNull();
  expect(session.config).toBeNull();
  expect(queryClient.getQueryData(["users"])).toBeUndefined();
  expect(options.agentChoices).toEqual({});
  expect(options.outDir).toBe("");
  expect(store.jobs.size).toBe(0);
});

afterEach(() => vi.restoreAllMocks());

it("keeps the Hub and node video cleanup options separate", async () => {
  vi.spyOn(client, "GET").mockResolvedValue({
    data: { delete_video: true, delete_node_video: false, default_formats: [], agent_choices: {} },
    response: new Response(),
  } as never);
  await loadConfig();
  expect(options.deleteVideo).toBe(true);
  expect(options.deleteNodeVideo).toBe(false);
  resetSession();
  expect(options.deleteNodeVideo).toBe(true); // 重置回默认：整理完成后两处都清理
});
