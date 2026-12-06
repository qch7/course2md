export interface PollOptions {
  /** 最长等待时间（毫秒），超过后返回 false */
  timeout: number;
  /** 第一次检查前的等待，给刚收到请求的服务一点时间真正退出 */
  delay?: number;
  /** 两次检查之间的间隔 */
  interval: number;
}

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * 反复调用 check，直到它返回 true 或超时。check 抛出的异常视为「还没好」，
 * 例如服务重启期间请求会直接失败。
 */
export async function pollUntil(check: () => Promise<boolean>, options: PollOptions): Promise<boolean> {
  const deadline = Date.now() + options.timeout;
  if (options.delay) await sleep(options.delay);
  while (Date.now() < deadline) {
    try {
      if (await check()) return true;
    } catch {
      // 服务还没恢复，稍后再试
    }
    await sleep(options.interval);
  }
  return false;
}
