// 詞的意思：滑鼠移過去、或用鍵盤選到才出現。整頁共用一塊，放在最外層，不會被表格的捲軸切掉。

import { el } from "./dom.js";
import { text } from "./text.js";

const GAP = 6; // 跟詞、跟視窗邊緣的距離
const bubble = el("div", { class: "help", id: "help", role: "tooltip", hidden: "" });
document.body.append(bubble);

const hide = () => {
  bubble.hidden = true;
};
// 換頁、捲動時詞已經不在原來的地方
window.addEventListener("hashchange", hide);
window.addEventListener("scroll", hide, true);

/** 移到 `node` 上就顯示 `name` 這個詞的意思，`text.js` 裡的 `<name>_help`。 */
export function explain(node, name) {
  const show = () => {
    bubble.textContent = text(`${name}_help`);
    bubble.hidden = false;
    place(node);
  };
  node.tabIndex = 0;
  node.setAttribute("aria-describedby", "help");
  node.addEventListener("pointerenter", show);
  node.addEventListener("focus", show);
  node.addEventListener("pointerleave", hide);
  node.addEventListener("blur", hide);
  return node;
}

/** 放在 `node` 下面，放不下就放上面；左右不超出視窗。 */
function place(node) {
  const at = node.getBoundingClientRect();
  const { width, height } = bubble.getBoundingClientRect();
  const below = at.bottom + GAP;
  const top = below + height > innerHeight ? at.top - GAP - height : below;
  const right = document.documentElement.clientWidth - GAP; // 不算捲軸
  const left = Math.max(GAP, Math.min(at.left, right - width));
  bubble.style.top = `${top}px`;
  bubble.style.left = `${left}px`;
}
