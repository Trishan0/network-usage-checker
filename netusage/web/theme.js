/* Light, dark or the system's choice. Loaded in <head> so the page never flashes. */
(() => {
  const system = matchMedia("(prefers-color-scheme: dark)");
  let choice = "auto";
  try { choice = localStorage.getItem("theme") || "auto"; } catch { /* storage blocked */ }
  if (!["auto", "light", "dark"].includes(choice)) choice = "auto";

  function apply() {
    document.documentElement.dataset.theme =
      choice === "auto" ? (system.matches ? "dark" : "light") : choice;
    for (const b of document.querySelectorAll("[data-choice]"))
      b.setAttribute("aria-pressed", String(b.dataset.choice === choice));
  }

  apply();
  system.addEventListener("change", apply);
  addEventListener("DOMContentLoaded", () => {
    apply();
    for (const b of document.querySelectorAll("[data-choice]"))
      b.onclick = () => {
        choice = b.dataset.choice;
        try { localStorage.setItem("theme", choice); } catch { /* lasts until reload */ }
        apply();
      };
  });
})();
