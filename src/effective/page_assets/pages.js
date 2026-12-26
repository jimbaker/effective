// What a form or a link answered in place (`effective.operating_pages.page`) needs beside htmx.
// A reader of the page by keyboard or by ear goes on from the new content, unless they are typing,
// or the page was read again by itself.
document.addEventListener("htmx:afterSettle", ({ detail }) => {
  if (document.activeElement === document.body && !refreshes(detail.requestConfig?.elt)) {
    document.querySelector("main").focus({ preventScroll: true });
  }
});
// Another page has its own address, styles, and place in the header, so the browser goes to it.
document.addEventListener("htmx:beforeSwap", ({ detail }) => {
  const { responseURL, responseText, status } = detail.xhr;
  const asked = new URL(detail.requestConfig.path, location.href).href;
  const answered = new DOMParser().parseFromString(responseText, "text/html");
  if (status === 401) {
    // The new body has no header of the person's, and nothing in it reads itself again.
    detail.shouldSwap = false;
    document.title = answered.title;
    document.body.replaceWith(answered.body);
  } else if (!answered.querySelector("main")) {
    detail.shouldSwap = false;
    unanswered(detail.requestConfig.elt);
  } else if (![asked, location.href.split("#")[0]].includes(responseURL)) {
    detail.shouldSwap = false;
    location.assign(responseURL);
  } else {
    leaving(answered.querySelector("body > header"));
  }
});
document.addEventListener("htmx:sendError", ({ detail }) => unanswered(detail.elt));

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

// What a page shows in place keeps what the person had: the parts they opened, their place in the
// panel while it is only read again, and the keyboard's place on a part they opened or closed. The
// header follows the answer, since what they may open can change.
let left = {};
function leaving(header) {
  const figure = document.querySelector("figure[data-view]");
  const parts = named();
  left = {
    header,
    opened: new Set([...parts].filter(([, part]) => part.open).map(([name]) => name)),
    focus: document.activeElement.id,
    at: [...parts].find(([, part]) => part.firstElementChild === document.activeElement)?.[0],
    panel: document.querySelector("main aside")?.scrollTop ?? 0,
    phases: document.querySelector("ol.run-phases")?.scrollLeft ?? 0,
    figure: figure && { view: figure.dataset.view, left: figure.scrollLeft, top: figure.scrollTop },
  };
}
document.addEventListener("htmx:afterSwap", ({ detail }) => {
  const again = refreshes(detail.requestConfig?.elt);
  const header = document.querySelector("body > header");
  if (left.header && left.header.outerHTML !== header.outerHTML) header.replaceWith(left.header);
  for (const [name, part] of named()) {
    if (left.opened?.has(name)) part.open = true;
    if (left.at === name) part.firstElementChild.focus({ preventScroll: true });
  }
  if (document.activeElement === document.body && left.focus) {
    document.getElementById(left.focus)?.focus({ preventScroll: true }); // it was in a part, shut until now
  }
  const panel = document.querySelector("main aside");
  if (again && panel) panel.scrollTop = left.panel;
  if (!again) said.textContent = document.querySelector("main [data-said]")?.dataset.said ?? "";
  phased(!again);
  framed(!again);
});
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
