import { type Ref, ref } from "vue";

export interface ConfirmOptions {
  title: string;
  message: string;
  detail?: string;
  confirmText?: string;
}

/** ConfirmDialog 对外暴露的接口；子组件只依赖它，不必引入组件本身的实例类型。 */
export interface ConfirmHandle {
  open(options: ConfirmOptions): Promise<boolean>;
}

/**
 * 页面级确认框：模板里写 `<ConfirmDialog ref="confirmation" />` 并把 dialog 绑定为 confirmation，
 * 业务代码只调用 confirm()。对话框尚未挂载（或已卸载）时视为取消，避免误操作。
 */
export function useConfirm(): {
  dialog: Ref<ConfirmHandle | null>;
  confirm: (options: ConfirmOptions) => Promise<boolean>;
} {
  const dialog = ref<ConfirmHandle | null>(null);

  async function confirm(options: ConfirmOptions): Promise<boolean> {
    return (await dialog.value?.open(options)) ?? false;
  }

  return { dialog, confirm };
}
