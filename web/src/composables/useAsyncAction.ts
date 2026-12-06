import { type Ref, ref } from "vue";

import { showError } from "@/stores/ui";

export interface ActionOptions {
  /** 失败时代替默认的 showError；需要在报错后额外刷新数据时使用，返回 Promise 时会等它完成再复位。 */
  onError?: (error: unknown) => void | Promise<void>;
}

/**
 * 一组按钮共用的「执行中」标记：执行期间 pending 为 true，失败时统一弹出错误，结束后复位。
 * 返回值为任务结果，失败时为 undefined，调用方据此决定是否继续后续步骤。
 */
export function useAsyncAction() {
  const pending = ref(false);

  async function run<T>(task: () => Promise<T>, options: ActionOptions = {}): Promise<T | undefined> {
    pending.value = true;
    try {
      return await task();
    } catch (error) {
      await (options.onError ?? showError)(error);
      return undefined;
    } finally {
      pending.value = false;
    }
  }

  return { pending, run };
}

/**
 * 与 useAsyncAction 相同，但记录的是正在处理的对象（如节点 id），
 * 列表里只有对应那一行的按钮显示「处理中」。
 */
export function useKeyedAction<K>() {
  const pending = ref(null) as Ref<K | null>;

  async function run<T>(key: K, task: () => Promise<T>, options: ActionOptions = {}): Promise<T | undefined> {
    pending.value = key;
    try {
      return await task();
    } catch (error) {
      await (options.onError ?? showError)(error);
      return undefined;
    } finally {
      pending.value = null;
    }
  }

  return { pending, run };
}
