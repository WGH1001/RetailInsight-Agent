import { onBeforeUnmount, onMounted } from "vue";

export function useEscapeClose(isOpen: () => boolean, onClose: () => void): void {
  function onKeydown(ev: KeyboardEvent): void {
    if (ev.key === "Escape" && isOpen()) {
      ev.stopPropagation();
      onClose();
    }
  }

  onMounted(() => document.addEventListener("keydown", onKeydown));
  onBeforeUnmount(() => document.removeEventListener("keydown", onKeydown));
}
