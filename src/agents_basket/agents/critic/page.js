
const form = document.getElementById("filters");
if (form) {
  const findings = [...document.querySelectorAll(".finding")];
  const count = document.getElementById("count");
  const toggle = document.getElementById("toggle");
  const apply = () => {
    const chosen = new FormData(form);
    const levels = chosen.getAll("level");
    const text = chosen.get("text").trim().toLowerCase();
    for (const finding of findings) {
      const { level, category, effort } = finding.dataset;
      finding.hidden = !(
        levels.includes(level) &&
        (!chosen.get("category") || category.split(" ").includes(chosen.get("category"))) &&
        (!chosen.get("effort") || effort === chosen.get("effort")) &&
        finding.textContent.toLowerCase().includes(text)
      );
    }
    for (const section of document.querySelectorAll(".level")) {
      section.hidden = !section.querySelector(".finding:not([hidden])");
    }
    const shown = findings.filter((finding) => !finding.hidden).length;
    count.textContent = `Showing ${shown} of ${findings.length} findings`;
  };
  form.addEventListener("input", apply);
  form.addEventListener("submit", (event) => event.preventDefault());
  toggle.addEventListener("click", () => {
    const open = toggle.textContent === "Open all";
    for (const finding of findings) finding.open = open;
    toggle.textContent = open ? "Close all" : "Open all";
  });
  form.hidden = false;
  apply();
}
