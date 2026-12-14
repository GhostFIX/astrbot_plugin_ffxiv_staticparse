/**
 * 0.2.0 内置浮动提示（替代浏览器系统 tooltip）。
 *
 * 目标：
 * - 桌面上鼠标移入**立即**显示，没有 1–2 秒延迟，也没有系统气泡；
 * - 手机上点一下显示、再点一下（或点空白处）收起；
 * - 靠近视口边缘自动翻转 / 夹紧，绝不超出可视区；
 * - 全站统一外观，深色 / 浅色主题都适配。
 *
 * 用法：给元素加 `data-tip="..."`（支持 `\n` 换行），或继续写 `title`——
 * 本模块会把所有 `title` 自动转成 `data-tip` 并删除 `title`，所以旧代码不用改。
 */

const TIP_ID = "dsh-tip";
const HOVER_QUERY = "(hover: hover) and (pointer: fine)";

let layer = null;
let current = null;
let currentTarget = null;
let hideTimer = 0;
let observer = null;
let installed = false;

function ensureLayer() {
  if (layer && layer.isConnected) return layer;
  layer = document.getElementById(TIP_ID);
  if (!layer) {
    layer = document.createElement("div");
    layer.id = TIP_ID;
    layer.className = "tip-layer";
    layer.setAttribute("role", "tooltip");
    layer.setAttribute("aria-hidden", "true");
    document.body.appendChild(layer);
  }
  return layer;
}

export function tipText(node) {
  if (!node) return "";
  const html = node.getAttribute("data-tip-html");
  if (html) return html;
  return node.getAttribute("data-tip") || "";
}

/** 把 `title` 迁到 `data-tip`，保证全站不再出现系统 tooltip。 */
export function migrateTitles(root = document) {
  const scope = root instanceof Element || root instanceof Document ? root : document;
  const nodes = [];
  if (scope.matches && scope.matches("[title]")) nodes.push(scope);
  if (scope.querySelectorAll) nodes.push(...scope.querySelectorAll("[title]"));
  for (const node of nodes) {
    const text = node.getAttribute("title");
    if (!node.hasAttribute("data-tip") && text) node.setAttribute("data-tip", text);
    node.removeAttribute("title");
  }
}

function render(node) {
  const box = ensureLayer();
  const html = tipText(node);
  if (!html) return false;
  box.innerHTML = html;
  box.classList.add("show");
  box.setAttribute("aria-hidden", "false");
  return true;
}

function place(node) {
  const box = ensureLayer();
  const rect = node.getBoundingClientRect();
  const gap = 8;
  const margin = 8;
  const width = box.offsetWidth;
  const height = box.offsetHeight;
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  // 默认放在下方；下方放不下就翻到上方；都放不下就贴在可视区内。
  let top = rect.bottom + gap;
  let flipped = false;
  if (top + height > vh - margin) {
    const above = rect.top - gap - height;
    if (above >= margin) {
      top = above;
      flipped = true;
    } else {
      top = Math.max(margin, Math.min(vh - height - margin, vh / 2 - height / 2));
    }
  }
  let left = rect.left;
  if (left + width > vw - margin) left = vw - width - margin;
  if (left < margin) left = margin;

  box.style.top = `${Math.round(top)}px`;
  box.style.left = `${Math.round(left)}px`;
  box.dataset.flipped = flipped ? "1" : "0";
  box.dataset.anchor = `${Math.round(rect.top)}:${Math.round(rect.left)}`;
}

export function showTip(node) {
  if (!node || !tipText(node)) return;
  clearTimeout(hideTimer);
  currentTarget = node;
  current = node;
  if (!render(node)) return;
  place(node);
}

export function hideTip(immediate = true) {
  clearTimeout(hideTimer);
  currentTarget = null;
  current = null;
  if (!layer) return;
  const finish = () => {
    layer.classList.remove("show");
    layer.setAttribute("aria-hidden", "true");
    layer.innerHTML = "";
  };
  if (immediate) finish();
  else hideTimer = window.setTimeout(finish, 120);
}

function reposition() {
  if (!current || !current.isConnected) {
    hideTip();
    return;
  }
  if (!tipText(current)) {
    hideTip();
    return;
  }
  render(current);
  place(current);
}

function visible() {
  return !!layer && layer.classList.contains("show");
}

function onPointerOver(event) {
  if (!window.matchMedia(HOVER_QUERY).matches) return;
  const node = event.target instanceof Element ? event.target.closest("[data-tip], [data-tip-html]") : null;
  if (!node || node === currentTarget) return;
  showTip(node);
}

function onPointerOut(event) {
  if (!window.matchMedia(HOVER_QUERY).matches) return;
  const node = event.target instanceof Element ? event.target.closest("[data-tip], [data-tip-html]") : null;
  if (!node) return;
  const to = event.relatedTarget instanceof Element
    ? event.relatedTarget.closest("[data-tip], [data-tip-html]") : null;
  if (to === node) return;
  hideTip(false);
}

function onPointerDown(event) {
  // 触摸 / 精确指针都处理：点到提示框本身不做动作，点别处先收起。
  if (layer && layer.contains(event.target)) return;
  if (window.matchMedia(HOVER_QUERY).matches) {
    // 桌面：点击空白顺手收起，避免残留。
    const node = event.target instanceof Element ? event.target.closest("[data-tip], [data-tip-html]") : null;
    if (!node) hideTip();
    return;
  }
  const node = event.target instanceof Element ? event.target.closest("[data-tip], [data-tip-html]") : null;
  if (!node) {
    hideTip();
    return;
  }
  if (currentTarget === node && visible()) {
    hideTip();
    return;
  }
  showTip(node);
}

export function installTips() {
  if (installed) return;
  installed = true;
  ensureLayer();
  migrateTitles(document);

  document.addEventListener("pointerover", onPointerOver, true);
  document.addEventListener("pointerout", onPointerOut, true);
  document.addEventListener("pointerdown", onPointerDown, true);
  window.addEventListener("scroll", () => { if (visible()) reposition(); }, true);
  window.addEventListener("resize", () => { if (visible()) reposition(); }, { passive: true });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideTip();
  });

  if (typeof MutationObserver === "function") {
    observer = new MutationObserver((records) => {
      let touched = false;
      for (const record of records) {
        // 忽略提示层自身的 DOM 变化：render() 会写 innerHTML，如果这里再
        // reposition -> render，就会形成无限循环，表现为页面卡死。
        if (layer && (record.target === layer || layer.contains(record.target))) continue;
        if (record.type === "attributes" && record.attributeName === "title") {
          migrateTitles(record.target);
          touched = true;
        } else if (record.type === "childList") {
          for (const node of record.addedNodes) {
            if (node.nodeType === 1) migrateTitles(node);
          }
          touched = true;
        }
      }
      if (touched && visible()) {
        requestAnimationFrame(() => { if (visible()) reposition(); });
      }
    });
    observer.observe(document.body, {
      subtree: true, childList: true, attributes: true, attributeFilter: ["title"],
    });
  }
}

/** 给一个元素补提示（用于动态创建、来不及被 observer 扫到的节点）。 */
export function setTip(node, text, { html = false } = {}) {
  if (!node) return node;
  node.setAttribute(html ? "data-tip-html" : "data-tip", text ?? "");
  node.removeAttribute("title");
  return node;
}
