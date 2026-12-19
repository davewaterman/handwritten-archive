// The homepage's only script. Without it every topic card and every bundle shows.
(() => {
  // Topics become tabs: show the tab list; Basecoat's tabs.js then hides all but one card.
  document.querySelectorAll(".topics [role=tablist]").forEach(list => { list.hidden = false; });

  // Year filter: one year at a time, undated, or all. Box order is never changed.
  const bar = document.querySelector(".years");
  if (!bar) return;
  bar.hidden = false;
  const folders = document.querySelectorAll(".folder[data-years]");
  bar.addEventListener("click", e => {
    const button = e.target.closest("button[data-year]");
    if (!button || button.disabled) return;
    const year = button.dataset.year;
    bar.querySelectorAll("button[data-year]").forEach(b => b.setAttribute("aria-pressed", String(b === button)));
    folders.forEach(f => {
      const years = f.dataset.years ? f.dataset.years.split(" ") : [];
      f.hidden = !(year === "all" || years.includes(year) || (year === "undated" && !years.length));
    });
  });
})();
