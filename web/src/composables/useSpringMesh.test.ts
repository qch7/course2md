import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, ref } from "vue";

import { type Placed, placeGroup } from "@/utils/meshLayout";

import { useSpringMesh } from "./useSpringMesh";

function host(placed: Placed[]) {
  const items = ref(placed);
  let api!: ReturnType<typeof useSpringMesh>;
  const wrapper = mount(
    defineComponent({
      setup() {
        api = useSpringMesh(items, ref("hub:hub"));
        return () => h("div");
      },
    }),
  );
  return { wrapper, items, api: () => api };
}

const node = (id: string) => ({ id, kind: "remote" as const, label: id, status: "on" as const });

function pointer(type: string, x: number, y: number): PointerEvent {
  const event = new MouseEvent(type, { clientX: x, clientY: y, button: 0 }) as PointerEvent;
  Object.defineProperty(event, "pointerId", { value: 1 });
  Object.defineProperty(event, "currentTarget", { value: document.createElement("div") });
  return event;
}

describe("useSpringMesh", () => {
  let queue: FrameRequestCallback[] = [];
  let now = 1000;

  beforeEach(() => {
    queue = [];
    now = 1000;
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => queue.push(callback));
    vi.stubGlobal("cancelAnimationFrame", () => undefined);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function frames(count: number): void {
    for (let index = 0; index < count; index += 1) {
      const callbacks = queue;
      queue = [];
      now += 17;
      for (const callback of callbacks) callback(now);
    }
  }

  it("starts every vertex at its home and settles without moving the layout much", () => {
    const placed = placeGroup("remote", [node("a"), node("b")]);
    const { api, wrapper } = host(placed);
    expect(api().pointOf(placed[0]!.key, { x: 0, y: 0 })).toEqual(placed[0]!.home);
    expect(api().hubPoint.value).toEqual({ x: 400, y: 190 });
    frames(600);
    expect(queue).toHaveLength(0);
    wrapper.unmount();
  });

  it("follows the pointer while dragging and swallows the click that ends the drag", () => {
    const placed = placeGroup("remote", [node("a")]);
    const { api, wrapper } = host(placed);
    frames(300);
    const key = placed[0]!.key;
    const before = api().pointOf(key, placed[0]!.home);
    api().startDrag(pointer("pointerdown", 100, 100), key);
    api().moveDrag(pointer("pointermove", 130, 80));
    expect(api().dragKey.value).toBe(key);
    expect(api().pointOf(key, placed[0]!.home).x).toBeCloseTo(before.x + 30);
    api().endDrag(pointer("pointerup", 130, 80));
    expect(api().dragKey.value).toBe("");
    const action = vi.fn();
    api().click(key, action);
    expect(action).not.toHaveBeenCalled();
    api().click(key, action);
    expect(action).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });

  it("treats a tiny pointer movement as a click and activates with Enter", () => {
    const placed = placeGroup("remote", [node("a")]);
    const { api, wrapper } = host(placed);
    const key = placed[0]!.key;
    api().startDrag(pointer("pointerdown", 100, 100), key);
    api().moveDrag(pointer("pointermove", 101, 101));
    api().endDrag(pointer("pointerup", 101, 101));
    const action = vi.fn();
    api().click(key, action);
    expect(action).toHaveBeenCalledTimes(1);
    api().keydown(new KeyboardEvent("keydown", { key: "Enter" }), key, action);
    expect(action).toHaveBeenCalledTimes(2);
    wrapper.unmount();
  });

  it("pops new vertices out of the hub and drops removed ones", async () => {
    const { api, items, wrapper } = host(placeGroup("remote", [node("a")]));
    frames(300);
    items.value = placeGroup("remote", [node("a"), node("b")]);
    await wrapper.vm.$nextTick();
    expect(api().positions.value["remote:b"]).toEqual({ x: 400, y: 190 });
    items.value = placeGroup("remote", [node("b")]);
    await wrapper.vm.$nextTick();
    expect(api().positions.value["remote:a"]).toBeUndefined();
    wrapper.unmount();
  });
});
