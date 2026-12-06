import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { pollUntil } from "./usePoll";

describe("pollUntil", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("waits for the initial delay, ignores failures and stops once the check passes", async () => {
    const check = vi
      .fn<() => Promise<boolean>>()
      .mockRejectedValueOnce(new Error("连接被拒绝"))
      .mockResolvedValueOnce(false)
      .mockResolvedValue(true);
    const result = pollUntil(check, { timeout: 60_000, delay: 1500, interval: 1000 });
    await vi.advanceTimersByTimeAsync(1499);
    expect(check).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(check).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(2000);
    await expect(result).resolves.toBe(true);
    expect(check).toHaveBeenCalledTimes(3);
  });

  it("gives up after the timeout", async () => {
    const check = vi.fn<() => Promise<boolean>>().mockResolvedValue(false);
    const result = pollUntil(check, { timeout: 3000, interval: 1000 });
    await vi.advanceTimersByTimeAsync(5000);
    await expect(result).resolves.toBe(false);
    expect(check).toHaveBeenCalledTimes(3);
  });
});
