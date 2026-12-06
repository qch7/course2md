import { computed, reactive, shallowRef } from "vue";

/**
 * 勾选集合。每次改动都换成新的 Set，依赖它的计算属性与模板一定会更新。
 * 返回 reactive 对象：模板和脚本里都直接读 selection.items / selection.size，不需要 .value。
 */
export function useSelection<T = string>(initial: Iterable<T> = []) {
  const items = shallowRef(new Set<T>(initial));
  const size = computed(() => items.value.size);

  function has(item: T): boolean {
    return items.value.has(item);
  }

  /** 切换单项；给出 checked 时按它设置（来自复选框的 change 事件）。 */
  function toggle(item: T, checked = !items.value.has(item)): void {
    setMany([item], checked);
  }

  function setMany(list: Iterable<T>, checked: boolean): void {
    const next = new Set(items.value);
    for (const item of list) {
      if (checked) next.add(item);
      else next.delete(item);
    }
    items.value = next;
  }

  /** 列表非空且每一项都已勾选。 */
  function allOf(list: readonly T[]): boolean {
    return list.length > 0 && list.every((item) => items.value.has(item));
  }

  /** 分组复选框：全部已选时全部取消，否则全部选上。 */
  function toggleAll(list: readonly T[]): void {
    setMany(list, !allOf(list));
  }

  function replace(list: Iterable<T>): void {
    items.value = new Set(list);
  }

  function clear(): void {
    items.value = new Set();
  }

  return reactive({ items, size, has, toggle, setMany, allOf, toggleAll, replace, clear });
}

export type Selection<T = string> = ReturnType<typeof useSelection<T>>;
