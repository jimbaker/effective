// What a form answered in place (`effective.operating_pages.page`) needs beside htmx.
// A reader of the page by keyboard or by ear goes on from the new content, unless they are typing.
document.addEventListener("htmx:afterSettle", () => {
  if (document.activeElement === document.body) {
    document.querySelector("main").focus({ preventScroll: true });
  }
});
// Another page has its own address, styles, and place in the header, so the browser goes to it.
document.addEventListener("htmx:beforeSwap", ({ detail }) => {
  const { responseURL, responseText, status } = detail.xhr;
  const asked = new URL(detail.requestConfig.path, location.href).href;
  if (status === 401) {
    detail.shouldSwap = false;
    location.reload(); // the header still links what the person could open while signed in
  } else if (!new DOMParser().parseFromString(responseText, "text/html").querySelector("main")) {
    detail.shouldSwap = false;
    unanswered(detail.requestConfig.elt);
  } else if (![asked, location.href.split("#")[0]].includes(responseURL)) {
    detail.shouldSwap = false;
    location.assign(responseURL);
  }
});
document.addEventListener("htmx:sendError", ({ detail }) => unanswered(detail.elt));

function unanswered(form) {
  const said = document.createElement("p");
  said.className = "note refused";
  said.setAttribute("role", "alert");
  said.textContent = "The answer could not be shown. Reload the page to see whether your action took effect.";
  form.querySelector("[role=alert]")?.remove();
  form.append(said);
}
