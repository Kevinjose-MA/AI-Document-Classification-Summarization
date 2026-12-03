// src/utils/layout.js
// id of the app's scrolling <main> element (Layout.jsx). The window itself does not
// scroll, so "scroll to top" must target this element.
export const MAIN_SCROLL_ID = "app-main";

export function scrollMainToTop() {
  const el = typeof document !== "undefined" ? document.getElementById(MAIN_SCROLL_ID) : null;
  if (el) el.scrollTo({ top: 0 });
}
