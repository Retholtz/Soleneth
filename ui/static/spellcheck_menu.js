/**
 * Soleneth - Right-Click Spellcheck Context Menu
 * Self-contained popup menu for chat inputs and textareas backed by Windows ISpellChecker
 * via pywebview RPC (window.pywebview.api.get_spellcheck_suggestions).
 */
(function () {
  "use strict";

  const MENU_ID = "solenethSpellcheckMenu";
  const STYLE_ID = "solenethSpellcheckMenuStyle";
  const CHAT_INPUT_IDS = new Set([
    "chatTextInput",
    "projectChatInput",
    "rpStoryChatInput",
    "hudChatInput",
  ]);
  const WORD_REGEX = /[A-Za-z\u00C0-\u024F']+(?:-[A-Za-z\u00C0-\u024F']+)*/g;
  const MIRROR_PROPS = [
    "font",
    "fontSize",
    "fontFamily",
    "fontWeight",
    "fontStyle",
    "letterSpacing",
    "wordSpacing",
    "lineHeight",
    "textTransform",
    "textIndent",
    "paddingTop",
    "paddingRight",
    "paddingBottom",
    "paddingLeft",
    "borderTopWidth",
    "borderRightWidth",
    "borderBottomWidth",
    "borderLeftWidth",
    "borderTopStyle",
    "borderRightStyle",
    "borderBottomStyle",
    "borderLeftStyle",
    "boxSizing",
    "tabSize",
    "direction",
    "textAlign",
  ];

  let activeMenu = null;
  let activeTarget = null;
  let focusedItemIdx = -1;
  let requestSeq = 0;

  function ensureStyles() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      .spellcheck-context-menu {
        position: fixed;
        z-index: 100200;
        min-width: 185px;
        max-width: 280px;
        padding: 4px 0;
        background: var(--bg-panel, var(--bg-glass, #262626));
        border: 1px solid var(--border-subtle, var(--border-glass, #3d3d3d));
        border-radius: 6px;
        box-shadow: 0 10px 28px rgba(0, 0, 0, 0.48);
        color: var(--text-main, #ffffff);
        font-family: var(--font-ui, "Segoe UI", system-ui, sans-serif);
        font-size: 12.5px;
        user-select: none;
        outline: none;
      }
      .spellcheck-menu-item {
        display: flex;
        align-items: center;
        justify-content: space-between;
        width: 100%;
        padding: 6px 12px;
        border: none;
        background: transparent;
        color: var(--text-main, #ffffff);
        font: inherit;
        text-align: left;
        cursor: pointer;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .spellcheck-menu-item:hover:not(:disabled),
      .spellcheck-menu-item.is-focused:not(:disabled) {
        background: var(--bg-hover, rgba(255, 255, 255, 0.1));
        color: var(--text-main, #ffffff);
      }
      .spellcheck-menu-item:disabled {
        color: var(--text-muted, #94a3b8);
        opacity: 0.55;
        cursor: default;
      }
      .spellcheck-menu-suggestion {
        font-weight: 700;
        color: var(--text-bright, var(--text-main, #ffffff));
      }
      .spellcheck-menu-status {
        padding: 5px 12px;
        font-size: 11.5px;
        color: var(--text-muted, #94a3b8);
        white-space: nowrap;
      }
      .spellcheck-menu-divider {
        height: 1px;
        margin: 4px 0;
        background: var(--border-subtle, var(--border-glass, #3d3d3d));
        opacity: 0.8;
      }
      .spellcheck-menu-shortcut {
        margin-left: 14px;
        font-size: 10.5px;
        color: var(--text-muted, #94a3b8);
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function isSpellcheckTarget(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.disabled || el.readOnly) return false;
    if (el.getAttribute("spellcheck") === "false") return false;
    const tag = el.tagName;
    if (CHAT_INPUT_IDS.has(el.id)) return true;
    if (tag === "TEXTAREA") return true;
    if (tag === "INPUT") {
      const t = (el.getAttribute("type") || "text").toLowerCase();
      return t === "text" || t === "search";
    }
    return false;
  }

  function trimWordToken(raw, start) {
    let s = start;
    let e = start + raw.length;
    while (s < e && (raw[s - start] === "'" || raw[s - start] === "-")) s++;
    while (e > s && (raw[e - start - 1] === "'" || raw[e - start - 1] === "-")) e--;
    const word = raw.slice(s - start, e - start);
    if (!word || !/[A-Za-z\u00C0-\u024F]/.test(word)) return null;
    return { word, start: s, end: e };
  }

  function extractWordTokens(text) {
    const tokens = [];
    if (!text) return tokens;
    WORD_REGEX.lastIndex = 0;
    let match;
    while ((match = WORD_REGEX.exec(text)) !== null) {
      const tok = trimWordToken(match[0], match.index);
      if (tok) tokens.push(tok);
    }
    return tokens;
  }

  function rectContainsPoint(rect, x, y, checkY, tol) {
    if (!rect || (rect.width === 0 && rect.height === 0)) return false;
    const inX = x >= rect.left - tol && x <= rect.right + tol;
    if (!checkY) return inX;
    return inX && y >= rect.top - tol && y <= rect.bottom + tol;
  }

  function compareRectToPoint(rect, x, y, checkY, tol) {
    if (checkY) {
      if (y < rect.top - tol) return 1;
      if (y > rect.bottom + tol) return -1;
    }
    if (x < rect.left - tol) return 1;
    if (x > rect.right + tol) return -1;
    return 0;
  }

  function findWordAtPoint(el, clientX, clientY) {
    const value = typeof el.value === "string" ? el.value : "";
    if (!value) return null;

    const tokens = extractWordTokens(value);
    if (tokens.length === 0) return null;

    const isTextarea = el.tagName === "TEXTAREA";
    const elRect = el.getBoundingClientRect();
    const cs = window.getComputedStyle(el);

    const mirror = document.createElement("div");
    mirror.setAttribute("aria-hidden", "true");
    mirror.style.position = "fixed";
    mirror.style.left = elRect.left + "px";
    mirror.style.top = elRect.top + "px";
    mirror.style.width = elRect.width + "px";
    mirror.style.height = elRect.height + "px";
    mirror.style.visibility = "hidden";
    mirror.style.pointerEvents = "none";
    mirror.style.overflow = "hidden";
    mirror.style.margin = "0";

    for (let i = 0; i < MIRROR_PROPS.length; i++) {
      const prop = MIRROR_PROPS[i];
      try {
        mirror.style[prop] = cs[prop];
      } catch (_) {}
    }

    if (isTextarea) {
      mirror.style.whiteSpace = "pre-wrap";
      mirror.style.overflowWrap = "break-word";
      mirror.style.wordBreak = cs.wordBreak || "normal";
    } else {
      mirror.style.whiteSpace = "pre";
      mirror.style.overflowWrap = "normal";
      mirror.style.wordBreak = "normal";
    }

    mirror.textContent = value;
    document.body.appendChild(mirror);

    try {
      mirror.scrollTop = el.scrollTop || 0;
      mirror.scrollLeft = el.scrollLeft || 0;

      const textNode = mirror.firstChild;
      if (!textNode || textNode.nodeType !== 3) return null;

      const tol = 3;
      const checkY = isTextarea;
      const range = document.createRange();

      // Check existing single-word selection first if right-clicked inside/near it
      const selStart = el.selectionStart;
      const selEnd = el.selectionEnd;
      if (typeof selStart === "number" && typeof selEnd === "number" && selStart !== selEnd) {
        const selectedRaw = value.slice(selStart, selEnd);
        if (!/\s/.test(selectedRaw)) {
          const selTok = trimWordToken(selectedRaw, selStart);
          if (selTok) {
            range.setStart(textNode, selTok.start);
            range.setEnd(textNode, selTok.end);
            const rects = range.getClientRects();
            for (let r = 0; r < rects.length; r++) {
              if (rectContainsPoint(rects[r], clientX, clientY, checkY, tol)) {
                return selTok;
              }
            }
          }
        }
      }

      // Binary search token spans against (clientX, clientY)
      let lo = 0;
      let hi = tokens.length - 1;
      while (lo <= hi) {
        const mid = (lo + hi) >> 1;
        const tok = tokens[mid];
        range.setStart(textNode, tok.start);
        range.setEnd(textNode, tok.end);
        const rects = range.getClientRects();
        if (!rects || rects.length === 0) {
          lo = mid + 1;
          continue;
        }
        let hit = false;
        for (let r = 0; r < rects.length; r++) {
          if (rectContainsPoint(rects[r], clientX, clientY, checkY, tol)) {
            hit = true;
            break;
          }
        }
        if (hit) return tok;

        const firstRect = rects[0];
        const lastRect = rects[rects.length - 1];
        const cmpFirst = compareRectToPoint(firstRect, clientX, clientY, checkY, tol);
        const cmpLast = compareRectToPoint(lastRect, clientX, clientY, checkY, tol);
        if (cmpFirst > 0) {
          hi = mid - 1;
        } else if (cmpLast < 0) {
          lo = mid + 1;
        } else {
          // Point sits vertically inside a wrapped token's bounding box; scan linearly around mid
          break;
        }
      }

      // Linear fallback across small neighbor window for wrapped lines / punctuation gaps
      const scanStart = Math.max(0, lo - 4);
      const scanEnd = Math.min(tokens.length - 1, hi + 4);
      for (let i = scanStart; i <= scanEnd; i++) {
        const tok = tokens[i];
        range.setStart(textNode, tok.start);
        range.setEnd(textNode, tok.end);
        const rects = range.getClientRects();
        for (let r = 0; r < rects.length; r++) {
          if (rectContainsPoint(rects[r], clientX, clientY, checkY, tol)) {
            return tok;
          }
        }
      }
      return null;
    } finally {
      if (mirror.parentNode) mirror.parentNode.removeChild(mirror);
    }
  }

  function closeMenu() {
    requestSeq++;
    if (activeMenu && activeMenu.parentNode) {
      activeMenu.parentNode.removeChild(activeMenu);
    }
    activeMenu = null;
    activeTarget = null;
    focusedItemIdx = -1;
  }

  function isOpen() {
    return Boolean(activeMenu && document.body.contains(activeMenu));
  }

  function getEnabledItems() {
    if (!activeMenu) return [];
    return Array.from(activeMenu.querySelectorAll(".spellcheck-menu-item:not(:disabled)"));
  }

  function setFocusedItem(idx) {
    const items = getEnabledItems();
    items.forEach((btn) => btn.classList.remove("is-focused"));
    if (items.length === 0) {
      focusedItemIdx = -1;
      return;
    }
    const wrapped = ((idx % items.length) + items.length) % items.length;
    focusedItemIdx = wrapped;
    items[wrapped].classList.add("is-focused");
  }

  function nudgeNativeSpellcheck(el) {
    if (!el) return;
    try {
      const prev = el.spellcheck;
      el.spellcheck = false;
      void el.offsetWidth;
      el.spellcheck = prev !== false;
    } catch (_) {}
  }

  function replaceWordInTarget(el, start, end, replacement) {
    if (!el) return;
    const prevScrollTop = el.scrollTop || 0;
    const prevScrollLeft = el.scrollLeft || 0;
    const prevValue = el.value;
    const expected = prevValue.slice(0, start) + replacement + prevValue.slice(end);

    el.focus();
    el.setSelectionRange(start, end);

    let applied = false;
    try {
      if (typeof document.execCommand === "function") {
        applied = document.execCommand("insertText", false, replacement) && el.value === expected;
      }
    } catch (_) {
      applied = false;
    }

    if (!applied) {
      if (typeof el.setRangeText === "function") {
        el.setRangeText(replacement, start, end, "end");
      } else {
        el.value = expected;
        const caret = start + replacement.length;
        el.setSelectionRange(caret, caret);
      }
      el.dispatchEvent(new Event("input", { bubbles: true }));
    }

    el.scrollTop = prevScrollTop;
    el.scrollLeft = prevScrollLeft;
  }

  async function copySelectionFromTarget(el, cut) {
    if (!el) return;
    const start = el.selectionStart;
    const end = el.selectionEnd;
    if (typeof start !== "number" || typeof end !== "number" || start === end) return;
    const selected = el.value.slice(start, end);
    let copied = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(selected);
        copied = true;
      }
    } catch (_) {
      copied = false;
    }
    if (!copied) {
      try {
        el.focus();
        el.setSelectionRange(start, end);
        document.execCommand(cut ? "cut" : "copy");
        return;
      } catch (_) {}
    }
    if (cut && copied) {
      replaceWordInTarget(el, start, end, "");
    }
  }

  async function pasteIntoTarget(el) {
    if (!el) return;
    const start = typeof el.selectionStart === "number" ? el.selectionStart : el.value.length;
    const end = typeof el.selectionEnd === "number" ? el.selectionEnd : el.value.length;
    let text = null;
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        text = await navigator.clipboard.readText();
      }
    } catch (_) {
      text = null;
    }
    if (typeof text === "string") {
      replaceWordInTarget(el, start, end, text);
      return;
    }
    try {
      el.focus();
      document.execCommand("paste");
    } catch (_) {}
  }

  function makeMenuItem(label, opts) {
    const options = opts || {};
    const btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("role", "menuitem");
    btn.className = "spellcheck-menu-item" + (options.suggestion ? " spellcheck-menu-suggestion" : "");
    btn.disabled = Boolean(options.disabled);

    const textSpan = document.createElement("span");
    textSpan.textContent = label;
    btn.appendChild(textSpan);

    if (options.shortcut) {
      const sc = document.createElement("span");
      sc.className = "spellcheck-menu-shortcut";
      sc.textContent = options.shortcut;
      btn.appendChild(sc);
    }

    if (typeof options.onClick === "function" && !options.disabled) {
      btn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        options.onClick();
      });
    }
    return btn;
  }

  function makeDivider() {
    const div = document.createElement("div");
    div.className = "spellcheck-menu-divider";
    div.setAttribute("role", "separator");
    return div;
  }

  function makeStatus(text) {
    const div = document.createElement("div");
    div.className = "spellcheck-menu-status";
    div.textContent = text;
    return div;
  }

  function positionMenu(menu, clientX, clientY) {
    menu.style.left = "0px";
    menu.style.top = "0px";
    menu.style.visibility = "hidden";
    document.body.appendChild(menu);

    const w = menu.offsetWidth || 200;
    const h = menu.offsetHeight || 120;
    const margin = 8;

    let left = clientX;
    let top = clientY;
    if (left + w + margin > window.innerWidth) {
      left = Math.max(margin, window.innerWidth - w - margin);
    }
    if (left < margin) left = margin;

    if (top + h + margin > window.innerHeight) {
      top = clientY - h;
    }
    if (top + h + margin > window.innerHeight) {
      top = Math.max(margin, window.innerHeight - h - margin);
    }
    if (top < margin) top = margin;

    menu.style.left = Math.round(left) + "px";
    menu.style.top = Math.round(top) + "px";
    menu.style.visibility = "visible";
  }

  function renderMenu(el, tok, spellResult, clientX, clientY) {
    ensureStyles();
    if (activeMenu && activeMenu.parentNode) {
      activeMenu.parentNode.removeChild(activeMenu);
    }

    const menu = document.createElement("div");
    menu.id = MENU_ID;
    menu.className = "spellcheck-context-menu";
    menu.setAttribute("role", "menu");

    // Prevent menu clicks from blurring the chat input or clearing set_input_focused
    const blockBlur = (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
    };
    menu.addEventListener("mousedown", blockBlur);
    menu.addEventListener("pointerdown", blockBlur);

    if (tok && spellResult) {
      if (spellResult.misspelled) {
        const sugs = Array.isArray(spellResult.suggestions) ? spellResult.suggestions.slice(0, 8) : [];
        if (sugs.length > 0) {
          sugs.forEach((sug) => {
            menu.appendChild(
              makeMenuItem(sug, {
                suggestion: true,
                onClick: () => {
                  const target = el;
                  closeMenu();
                  replaceWordInTarget(target, tok.start, tok.end, sug);
                },
              })
            );
          });
        } else {
          menu.appendChild(makeStatus("No spelling suggestions"));
        }

        menu.appendChild(makeDivider());
        menu.appendChild(
          makeMenuItem(`Add "${tok.word}" to dictionary`, {
            onClick: async () => {
              const target = el;
              closeMenu();
              try {
                if (window.pywebview?.api?.spellcheck_add_word) {
                  await window.pywebview.api.spellcheck_add_word(tok.word);
                }
              } catch (_) {}
              nudgeNativeSpellcheck(target);
              target.focus();
            },
          })
        );
        menu.appendChild(
          makeMenuItem("Ignore", {
            onClick: async () => {
              const target = el;
              closeMenu();
              try {
                if (window.pywebview?.api?.spellcheck_ignore_word) {
                  await window.pywebview.api.spellcheck_ignore_word(tok.word);
                }
              } catch (_) {}
              nudgeNativeSpellcheck(target);
              target.focus();
            },
          })
        );
      } else if (spellResult.available !== false) {
        menu.appendChild(makeStatus("No spelling issues"));
      }
      menu.appendChild(makeDivider());
    }

    const hasSelection =
      typeof el.selectionStart === "number" &&
      typeof el.selectionEnd === "number" &&
      el.selectionStart !== el.selectionEnd;

    menu.appendChild(
      makeMenuItem("Cut", {
        shortcut: "Ctrl+X",
        disabled: !hasSelection,
        onClick: () => {
          const target = el;
          closeMenu();
          copySelectionFromTarget(target, true);
        },
      })
    );
    menu.appendChild(
      makeMenuItem("Copy", {
        shortcut: "Ctrl+C",
        disabled: !hasSelection,
        onClick: () => {
          const target = el;
          closeMenu();
          copySelectionFromTarget(target, false);
        },
      })
    );
    menu.appendChild(
      makeMenuItem("Paste", {
        shortcut: "Ctrl+V",
        onClick: () => {
          const target = el;
          closeMenu();
          pasteIntoTarget(target);
        },
      })
    );

    activeMenu = menu;
    activeTarget = el;
    focusedItemIdx = -1;
    positionMenu(menu, clientX, clientY);
  }

  document.addEventListener("contextmenu", async (e) => {
    const el = e.target;
    if (!isSpellcheckTarget(el)) return;

    e.preventDefault();
    e.stopPropagation();

    const seq = ++requestSeq;
    const tok = findWordAtPoint(el, e.clientX, e.clientY);

    if (document.activeElement !== el) {
      el.focus();
    }
    if (tok) {
      try {
        el.setSelectionRange(tok.start, tok.end);
      } catch (_) {}
    }

    let spellResult = null;
    if (tok && window.pywebview && window.pywebview.api && window.pywebview.api.get_spellcheck_suggestions) {
      try {
        spellResult = await window.pywebview.api.get_spellcheck_suggestions(tok.word);
      } catch (_) {
        spellResult = null;
      }
      if (seq !== requestSeq) return;
    }

    renderMenu(el, tok, spellResult, e.clientX, e.clientY);
  });

  document.addEventListener(
    "keydown",
    (e) => {
      if (!isOpen()) return;
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        const target = activeTarget;
        closeMenu();
        if (target && document.activeElement !== target) {
          target.focus();
        }
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        e.stopPropagation();
        setFocusedItem(focusedItemIdx + 1);
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        e.stopPropagation();
        setFocusedItem(focusedItemIdx <= 0 ? getEnabledItems().length - 1 : focusedItemIdx - 1);
      } else if (e.key === "Enter" && focusedItemIdx >= 0) {
        const items = getEnabledItems();
        if (items[focusedItemIdx]) {
          e.preventDefault();
          e.stopPropagation();
          items[focusedItemIdx].click();
        }
      }
    },
    true
  );

  const closeIfOutside = (e) => {
    if (!isOpen()) return;
    if (e && e.target && e.target.closest && e.target.closest("#" + MENU_ID)) return;
    closeMenu();
  };

  document.addEventListener("pointerdown", closeIfOutside, true);
  document.addEventListener("mousedown", closeIfOutside, true);
  document.addEventListener("scroll", () => { if (isOpen()) closeMenu(); }, true);
  window.addEventListener("blur", closeMenu);
  window.addEventListener("resize", closeMenu);

  window.SolenethSpellcheck = {
    close: closeMenu,
    isOpen: isOpen,
  };
})();
