// 刪除一次回測：先問過，按了確認才刪。

import { call } from "./api.js";
import { el } from "./dom.js";
import { text } from "./text.js";

/**
 * `facts` 是哪一次，一行一個。刪掉之後叫 `onDelete`，給它資料夾的名字。
 * 離開這頁（`signal`）就當作取消。
 */
export function askDelete(run, facts, onDelete, signal) {
  // 預設停在「取消」，不小心按 Enter 也不會刪
  const cancel = el("button", { type: "button", autofocus: "" }, text("cancel"));
  const confirm = el("button", { type: "button", class: "danger" }, text("delete"));
  const failure = el("p", { class: "warning", role: "alert", hidden: "" });
  const dialog = el(
    "dialog",
    { "aria-labelledby": "delete-title" },
    el("h3", { id: "delete-title" }, text("delete_title")),
    ...facts.map((fact) => el("p", {}, fact)),
    el("p", { class: "warning muted" }, text("delete_warning")),
    failure,
    el("div", { class: "buttons" }, cancel, confirm),
  );

  cancel.addEventListener("click", () => dialog.close());
  signal.addEventListener("abort", () => dialog.close());
  dialog.addEventListener("close", () => dialog.remove()); // 按 Esc 也會到這裡
  confirm.addEventListener("click", async () => {
    confirm.disabled = true;
    try {
      await call(`runs/${encodeURIComponent(run.name)}`, { method: "DELETE" });
    } catch (error) {
      confirm.disabled = false;
      failure.textContent = text("delete_failed", error.message);
      failure.hidden = false;
      return;
    }
    dialog.close();
    onDelete(run.name);
  });
  document.body.append(dialog);
  dialog.showModal();
}
