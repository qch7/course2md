import { describe, expect, it } from "vitest";
import { computed } from "vue";

import { useSelection } from "./useSelection";

describe("useSelection", () => {
  it("toggles single items and follows an explicit checked state", () => {
    const selection = useSelection(["a"]);
    selection.toggle("b");
    expect([...selection.items]).toEqual(["a", "b"]);
    selection.toggle("a");
    expect(selection.has("a")).toBe(false);
    selection.toggle("b", true);
    expect(selection.has("b")).toBe(true);
    selection.toggle("c", false);
    expect(selection.size).toBe(1);
  });

  it("selects a whole group, and clears it once everything is selected", () => {
    const selection = useSelection<string>();
    const group = ["x", "y"];
    expect(selection.allOf(group)).toBe(false);
    selection.toggle("x");
    selection.toggleAll(group);
    expect(selection.allOf(group)).toBe(true);
    selection.toggleAll(group);
    expect(selection.size).toBe(0);
    expect(selection.allOf([])).toBe(false);
  });

  it("replaces the set on every change so dependent computeds update", () => {
    const selection = useSelection<number>();
    const count = computed(() => selection.items.size);
    const before = selection.items;
    selection.setMany([1, 2, 3], true);
    expect(selection.items).not.toBe(before);
    expect(count.value).toBe(3);
    selection.replace([7]);
    expect(count.value).toBe(1);
    selection.clear();
    expect(count.value).toBe(0);
  });
});
