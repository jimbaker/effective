// What a form or a link answered in place (`effective.operating_pages.page`) needs beside htmx.
// A reader of the page by keyboard or by ear goes on from the new content, unless they are typing,
// or the page was read again by itself.
document.addEventListener("htmx:afterSettle", ({ detail }) => {
  if (document.activeElement === document.body && !refreshes(detail.requestConfig?.elt)) {
    document.querySelector("main").focus({ preventScroll: true });
  }
});
// Another page has its own address, styles, and place in the header, so the browser goes to it. A
// page that says what a decision became is the one open here, or the server would not have said it.
document.addEventListener("htmx:beforeSwap", ({ detail }) => {
  const { responseURL, responseText, status } = detail.xhr;
  const asked = new URL(detail.requestConfig.path, location.href).href;
  const answered = new DOMParser().parseFromString(responseText, "text/html");
  if (unasked(detail) && (paused() || dialog())) {
    detail.shouldSwap = false; // it was paused, or a decision asked for, after this one was sent
    offered();
  } else if (status === 401) {
    // The new body has no header of the person's, and nothing in it reads itself again.
    detail.shouldSwap = false;
    document.title = answered.title;
    document.body.replaceWith(answered.body);
    document.body.append(said);
    said.textContent = document.querySelector("main .note")?.textContent ?? "";
    document.querySelector("main").focus({ preventScroll: true });
  } else if (!answered.querySelector("main")) {
    detail.shouldSwap = false;
    unanswered(detail.requestConfig.elt);
  } else if (status >= 400 && dialog()?.contains(detail.requestConfig.elt) && answered.querySelector("main .note")) {
    detail.shouldSwap = false;
    refused(answered.querySelector("main"));
  } else if (answered.querySelector("main [data-confirm]")) {
    detail.shouldSwap = false;
    confirming(answered.querySelector("main"));
  } else if (!answered.querySelector("main [data-told]") && ![asked, location.href.split("#")[0]].includes(responseURL)) {
    detail.shouldSwap = false;
    location.assign(responseURL);
  } else {
    leaving(answered.querySelector("body > header"));
  }
});
document.addEventListener("htmx:sendError", ({ detail }) => unanswered(detail.elt));

// A decision is asked for again over the page it was made from, which stays as it was: what the
// person typed elsewhere, and the keyboard's place on the button they pressed, to which it goes
// back when they cancel. The keyboard starts on Go back, so a key held down decides nothing. The
// dialog is in `main`, so what the decision leads to takes its place, and no page is read again
// under it. Once the decision is sent, it can no longer be canceled.
function dialog() {
  return document.querySelector("main > dialog");
}
// Puts the page `asked` in the dialog, opening it unless a decision was already asked for.
function confirming(asked) {
  const over = dialog() ?? opening();
  const back = over.querySelector("[data-cancel]");
  over.replaceChildren(...asked.childNodes);
  over.querySelectorAll(".above, nav").forEach((each) => each.remove());
  over.setAttribute("aria-label", over.querySelector("h1").textContent);
  over.removeAttribute("data-sent");
  over.querySelector("[data-confirm]")?.setAttribute("hx-boost", "true");
  if (!over.querySelector("[data-cancel]")) over.append(back);
  const under = document.createElement("p");
  under.setAttribute("role", "status");
  over.append(under);
  const cancel = over.querySelector("[data-cancel]");
  cancel.setAttribute("hx-boost", "false"); // it closes the dialog, and asks for no page
  htmx.process(over);
  if (!over.open) over.showModal();
  cancel.focus();
}
function opening() {
  const over = document.createElement("dialog");
  over.addEventListener("close", () => over.remove());
  over.addEventListener("cancel", (event) => {
    if (over.matches("[data-sent]")) event.preventDefault();
  });
  document.querySelector("main").append(over);
  return over;
}
function deciding(source, words) {
  const over = dialog();
  if (!over?.contains(source)) return;
  over.toggleAttribute("data-sent", words !== "");
  over.querySelector("[role=status]").textContent = words;
}
document.addEventListener("htmx:beforeRequest", ({ detail }) => deciding(detail.elt, "Recording your decision."));
document.addEventListener("htmx:afterRequest", ({ detail }) => deciding(detail.elt, ""));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && dialog()?.matches("[data-sent]")) event.preventDefault();
}, true);
document.addEventListener("click", (event) => {
  const over = dialog();
  if (!over?.contains(event.target) || !event.target.closest("[data-cancel]")) return;
  event.preventDefault();
  if (!over.matches("[data-sent]")) over.close();
});
// A refusal takes the question's place in its dialog, with any decision that stands beside it.
function refused(asked) {
  asked.querySelector(".note").setAttribute("role", "alert");
  confirming(asked);
}

// A link under `data-in-place` shows its page here; with Shift, the page `data-beside` names, which
// adds to what is chosen. A click that opens a tab or a window is left to the browser.
document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-in-place] a[href]");
  if (link === null || event.button || event.ctrlKey || event.metaKey || event.altKey) return;
  event.preventDefault();
  const to = (event.shiftKey && link.dataset.beside) || link.getAttribute("href");
  htmx.ajax("GET", to, { source: link.closest("[data-in-place]") });
});
// The graph, or the row of phases, follows a mouse that drags it. A press that moves
// less than `SHAKES` pixels is a click, and a longer one chooses nothing. Touch scrolls by itself.
const SHAKES = 4;
const DRAGGED = "figure[data-view], ol.run-phases";
let held = null;
document.addEventListener("pointerover", ({ target }) => {
  const pane = target.closest?.(DRAGGED);
  pane?.classList.toggle("drags", overflows(pane));
});
document.addEventListener("pointerdown", (event) => {
  const pane = event.target.closest(DRAGGED);
  held = null;
  if (event.pointerType === "touch" || event.button || pane === null || !overflows(pane)) return;
  const box = pane.getBoundingClientRect();
  const bar = event.clientX - box.left > pane.clientWidth || event.clientY - box.top > pane.clientHeight;
  if (bar) return;
  held = { on: pane.matches("figure") ? "figure[data-view]" : "ol.run-phases", x: event.clientX, y: event.clientY };
});
document.addEventListener("pointermove", (event) => {
  if (held === null || held.done) return;
  if (!event.buttons) return void (held = null);
  const [across, down] = [event.clientX - held.x, event.clientY - held.y];
  if (!held.moved && Math.hypot(across, down) < SHAKES) return;
  const pane = document.querySelector(held.on); // a refresh may have drawn it again
  if (pane === null) return void (held = null);
  pane.classList.add("drags", "dragging");
  pane.scrollBy({ left: -across, top: -down, behavior: "instant" });
  held = { ...held, moved: true, x: event.clientX, y: event.clientY };
});
for (const end of ["pointerup", "pointercancel"]) {
  document.addEventListener(end, () => {
    if (held === null) return;
    document.querySelector(held.on)?.classList.remove("dragging");
    held.done = true;
  });
}
window.addEventListener("click", (event) => {
  if (held?.moved && event.detail) {
    event.preventDefault();
    event.stopPropagation();
  }
  held = null;
}, true);
document.addEventListener("dragstart", (event) => {
  if (event.target.closest?.(DRAGGED)) event.preventDefault(); // a link would be carried off instead
});
function overflows(pane) {
  return pane.scrollWidth > pane.clientWidth || pane.scrollHeight > pane.clientHeight;
}

// A page that reads itself again has a button that pauses it. The browser keeps the choice in the
// cookie of `effective.display`, so every page it has open or opens is paused, until a person
// resumes one. Pausing also drops an automatic refresh under way. A refresh the person asks for
// says so in a header, which tells it from an automatic one.
const UPDATES = "effective-display-updates=";
const ASKED = "Effective-Asked";
let reading = null;
// Tells the other pages this browser has open, each of which drops its own reading.
const others = new BroadcastChannel("effective-updates");
others.addEventListener("message", ({ data }) => {
  if (data === "paused") reading?.abort();
  offered();
});
document.addEventListener("htmx:beforeRequest", (event) => {
  if (!unasked(event.detail)) return;
  if (!paused() && !dialog()) return void (reading = event.detail.xhr);
  event.preventDefault();
  offered(); // it was paused from another page
});
document.addEventListener("click", ({ target }) => {
  const source = target.closest("[data-refresh]");
  if (target.id === "pause") {
    const chosen = paused() ? "itself" : "asked";
    document.cookie = `${UPDATES}${chosen}; path=/; max-age=31536000; samesite=lax`;
    if (paused()) reading?.abort();
    others.postMessage(paused() ? "paused" : "resumed");
    offered();
  } else if (target.id === "update-now") {
    htmx.ajax("GET", source.getAttribute("hx-get"), { source, headers: { [ASKED]: "1" } });
  }
});
window.addEventListener("pageshow", offered);
document.addEventListener("visibilitychange", offered);
offered();
// The Display page, once saved, tells the other pages what it holds, as pressing Pause does.
if (document.querySelector("[data-saved]")) others.postMessage(paused() ? "paused" : "resumed");

// Whether a request is an automatic refresh, and not one the person asked for.
function unasked({ requestConfig }) {
  return refreshes(requestConfig.elt) && !requestConfig.headers[ASKED];
}

function paused() {
  return document.cookie.split("; ").includes(`${UPDATES}asked`);
}

function offered() {
  const [pause, now] = ["pause", "update-now"].map((id) => document.getElementById(id));
  if (pause === null) return;
  pause.textContent = paused() ? "Resume updates" : "Pause updates";
  pause.hidden = false;
  now.hidden = !paused();
}

// What a page shows in place keeps what the person had: the parts they opened, their place in the
// panel while it is only read again, and the keyboard's place on a part they opened or closed. The
// header follows the answer, since what they may open can change.
let left = {};
function leaving(header) {
  const figure = document.querySelector("figure[data-view]");
  const parts = named();
  left = {
    header,
    standing: standing(),
    opened: new Set([...parts].filter(([, part]) => part.open).map(([name]) => name)),
    focus: placed(document.activeElement),
    at: [...parts].find(([, part]) => part.firstElementChild === document.activeElement)?.[0],
    panel: document.querySelector("main aside")?.scrollTop ?? 0,
    phases: document.querySelector("ol.run-phases")?.scrollLeft ?? 0,
    rows: [...document.querySelectorAll("main .rows")].map((table) => table.scrollLeft),
    figure: figure && { view: figure.dataset.view, left: figure.scrollLeft, top: figure.scrollTop },
  };
}
document.addEventListener("htmx:afterSwap", ({ detail }) => {
  const again = refreshes(detail.requestConfig?.elt);
  const header = document.querySelector("body > header");
  if (left.header && left.header.outerHTML !== header.outerHTML) header.replaceWith(left.header);
  offered(); // a hidden button could not have the keyboard's place back
  for (const [name, part] of named()) {
    if (left.opened?.has(name)) part.open = true;
    if (left.at === name) part.firstElementChild.focus({ preventScroll: true });
  }
  if (document.activeElement === document.body && left.focus) {
    const { id, to, words, nth } = left.focus; // it may be in a part, shut until now
    const place = document.getElementById(id) ?? alike(to, words)[nth];
    const shut = place?.closest("details:not([open])")?.firstElementChild;
    for (const next of [place, shut, document.querySelector("main")]) {
      if (document.activeElement === document.body) next?.focus({ preventScroll: true });
    }
  }
  const panel = document.querySelector("main aside");
  if (again && panel) panel.scrollTop = left.panel;
  const tables = document.querySelectorAll("main .rows");
  if (tables.length === left.rows?.length) tables.forEach((table, nth) => { table.scrollLeft = left.rows[nth]; });
  const chose = again ? "" : document.querySelector("main [data-said]")?.dataset.said ?? "";
  const became = detail.requestConfig?.verb === "post" ? "main :is([data-told], .note.refused)" : "main [data-told]";
  const told = document.querySelector(became)?.textContent ?? "";
  const moved = standing() === left.standing ? "" : standing();
  if (!again || moved || told) said.textContent = [told, chose, moved].filter(Boolean).join(". ");
  phased(!again);
  framed(!again);
});
// Where the keyboard is, if anywhere: an element's id, or where a link leads, its words, and which
// of those alike it is. A button or a field is known by its id alone, since one with the same words
// can act on something else.
function placed(element) {
  if (element === document.body) return null;
  const [to, words] = [element.getAttribute("href"), element.textContent];
  return { id: element.id, to, words, nth: alike(to, words).indexOf(element) };
}
function alike(to, words) {
  const links = to === null ? [] : [...document.querySelectorAll("a[href]")];
  return links.filter((each) => each.getAttribute("href") === to && each.textContent === words);
}
// The parts that open, each by the step it is of, the words it opens under, and which of those
// alike it is.
function named() {
  const parts = new Map();
  for (const part of document.querySelectorAll("main details")) {
    const step = part.closest("[data-step]")?.dataset.step ?? "";
    const words = part.firstElementChild.textContent;
    let nth = 0;
    while (parts.has(JSON.stringify([step, words, nth]))) nth += 1;
    parts.set(JSON.stringify([step, words, nth]), part);
  }
  return parts;
}
// What a click chose, for a person who hears the page: it outlasts the content that is replaced.
const said = document.createElement("div");
said.className = "unseen";
said.setAttribute("role", "status");
document.body.append(said);

// A graph opens on what is chosen in it, or on its first step. While its view is the same it stays
// where it was scrolled to, unless a new choice is out of sight in it.
phased(true);
framed(true);

// The row of phases stays where it was scrolled to, unless the phase just chosen is out of
// sight in it.
function phased(chose) {
  const row = document.querySelector("ol.run-phases");
  if (row === null) return;
  row.scrollLeft = left.phases ?? 0;
  const phase = document.activeElement.closest(".run-phases li") ?? row.querySelector(".whole, .some");
  if (!chose || phase === null || within(phase, row)) return;
  const [box, frame] = [phase, row].map((each) => each.getBoundingClientRect());
  row.scrollLeft += (box.left + box.right) / 2 - (frame.left + frame.right) / 2;
}

function framed(chose) {
  const figure = document.querySelector("figure[data-view]");
  if (figure === null) return;
  const marks = [...figure.querySelectorAll(".ev-g-mark")];
  const node = marks[0] ?? figure.querySelector(".ev-g-node");
  if (node === null) return;
  const same = left.figure?.view === figure.dataset.view;
  if (same) figure.scrollTo(left.figure.left, left.figure.top);
  // All that is chosen, where the frame is large enough for it, and otherwise the first of it.
  const [frame, first] = [figure, node].map((each) => each.getBoundingClientRect());
  const all = around(marks.length ? marks : [node]);
  const fits = all.right - all.left <= frame.width && all.bottom - all.top <= frame.height;
  const seen = marks.filter((mark) => within(mark, figure)).length;
  if (same && (!chose || seen === marks.length || (seen && !fits))) return;
  const box = fits ? all : first;
  const down = fits && marks.length ? (frame.height - (box.bottom - box.top)) / 2 : frame.height / 4;
  figure.scrollBy((box.left + box.right) / 2 - frame.left - frame.width / 2, box.top - frame.top - down);
}

function around(nodes) {
  const boxes = nodes.map((node) => node.getBoundingClientRect());
  return {
    left: Math.min(...boxes.map((box) => box.left)),
    right: Math.max(...boxes.map((box) => box.right)),
    top: Math.min(...boxes.map((box) => box.top)),
    bottom: Math.max(...boxes.map((box) => box.bottom)),
  };
}

// Whether a node is in sight: its middle is, since an edge of it alone reads as nothing.
function within(mark, figure) {
  const [box, frame] = [mark, figure].map((each) => each.getBoundingClientRect());
  const [x, y] = [(box.left + box.right) / 2, (box.top + box.bottom) / 2];
  return x > frame.left && x < frame.right && y > frame.top && y < frame.bottom;
}

// What the page says of the work it shows, for a person who hears it when that changes.
function standing() {
  return document.querySelector("main [data-standing]")?.dataset.standing ?? "";
}

function refreshes(source) {
  return source?.matches("[data-refresh]") ?? false;
}

function unanswered(source) {
  const alert = document.createElement("p");
  alert.className = "note refused";
  alert.setAttribute("role", "alert");
  alert.textContent = source.matches("form")
    ? "The answer could not be shown. Reload the page to see whether your action took effect."
    : "This page could not be read again, so it may be out of date. Reload it to try once more.";
  const shown = source.matches("form") ? source : document.querySelector("main");
  shown.querySelector("[role=alert]")?.remove();
  shown.append(alert);
}
