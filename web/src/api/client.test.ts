import { afterEach, expect, it, vi } from "vitest";

afterEach(() => vi.unstubAllGlobals());

it("rejects HTTP responses from an earlier login session", async () => {
  let finish!: (response: Response) => void;
  vi.stubGlobal(
    "fetch",
    vi.fn(() => new Promise<Response>((resolve) => (finish = resolve))),
  );
  vi.resetModules();
  const { client, resetApiSession } = await import("./client");
  const pending = client.GET("/api/v1/jobs", { baseUrl: "http://localhost" });
  await vi.waitFor(() => expect(finish).toBeDefined());
  resetApiSession();
  finish(
    new Response(JSON.stringify({ jobs: [{ id: "private" }] }), {
      headers: { "Content-Type": "application/json" },
    }),
  );
  await expect(pending).rejects.toThrow("登录状态已变更");
});

it("declares JSON on body-less writes so the origin guard accepts them", async () => {
  const seen: Request[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request) => {
      seen.push(request);
      return new Response(JSON.stringify({ ok: true }), { headers: { "Content-Type": "application/json" } });
    }),
  );
  vi.resetModules();
  const { client } = await import("./client");
  // 停止任务没有请求体；曾因缺少 Content-Type 被服务端当作跨站请求拒绝
  await client.POST("/api/v1/jobs/{job_id}/cancel", {
    baseUrl: "http://localhost",
    params: { path: { job_id: "one" } },
  });
  expect(seen[0].headers.get("content-type")).toBe("application/json");
});

it("turns a proxy's HTML 413 page into a readable ApiError", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () => new Response("<html><body>413 Request Entity Too Large</body></html>", { status: 413 }),
    ),
  );
  vi.resetModules();
  const { importBundle, ApiError } = await import("./client");
  const error = await importBundle(new File(["zip"], "a.c2m.zip")).catch((caught: unknown) => caught);
  expect(error).toBeInstanceOf(ApiError);
  expect((error as InstanceType<typeof ApiError>).status).toBe(413);
  expect((error as Error).message).toContain("上传大小");
});

it("reports the server's own error message and a non-JSON success as ApiError", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ error: "插件包格式无效" }), { status: 400 }))
      .mockResolvedValueOnce(new Response("<html>gateway</html>", { status: 200 })),
  );
  vi.resetModules();
  const { importPlugin } = await import("./client");
  await expect(importPlugin(new File(["x"], "p.zip"))).rejects.toThrow("插件包格式无效");
  await expect(importPlugin(new File(["x"], "p.zip"))).rejects.toThrow("反向代理");
});

it("signals an expired login from uploads like other requests", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ error: "请先登录" }), { status: 401 })),
  );
  vi.resetModules();
  const { importBundle } = await import("./client");
  const seen = vi.fn();
  window.addEventListener("course2md:unauthorized", seen);
  await expect(importBundle(new File(["zip"], "a.c2m.zip"))).rejects.toThrow("请先登录");
  window.removeEventListener("course2md:unauthorized", seen);
  expect(seen).toHaveBeenCalledOnce();
});
