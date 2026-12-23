(() => {
  "use strict";
  // Without this script the page is one long document. With it, the overview drives a single open entry.
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const table = $(".weave-overview");
  const body = table.tBodies[0];
  const rows = $$("tr[data-name]", body);
  const heads = $$("thead th[data-release]", table);
  const releases = heads.map(th => th.dataset.release);
  const byName = new Map(rows.map(row => [row.dataset.name, row]));
  const search = $("[name=search]");
  const sort = $("[name=sort]");
  const filter = $("[name=filter]");
  let current = "about";

  document.body.classList.add("has-script");
  $(".tools").hidden = $(".back").hidden = false;
  for (const cell of $$("td[data-coverage]", body)) {
    cell.classList.toggle("is-mid", cell.dataset.coverage >= 55 && cell.dataset.coverage < 70);
    cell.classList.toggle("is-deep", cell.dataset.coverage >= 70);
  }

  // One list answers "what does this release offer?" and "what deserves a closer look?"
  const plain = text => text.replaceAll("_", " ").toLowerCase().trim();
  const mapped = (row, index) => !row.cells[index + 1].classList.contains("is-none");
  const flags = {
    differs: "Differs between releases",
    coverage: "Uneven coverage",
    excluded: "All values excluded",
    flagged: "Often outside the limits",
    missing: "Missing output",
    withheld: "Withheld",
  };
  const tests = new Map([["", () => true]]);
  function option(parent, value, label, test) {
    const count = rows.filter(test).length;
    if (value && !count) return;
    tests.set(value, test);
    parent.append(new Option(`${label} (${count})`, value));
  }
  option(filter, "", "All concepts", () => true);
  const available = document.createElement("optgroup");
  available.label = "By release";
  releases.forEach((release, i) => option(available, `release ${release}`, `Mapped in ${release}`, row => mapped(row, i)));
  const notable = document.createElement("optgroup");
  notable.label = "Worth a closer look";
  for (const [key, label] of Object.entries(flags)) {
    option(notable, key, label, row => {
      const prompts = row.dataset.prompts.split(" ");
      return prompts.includes(key) || (key === "flagged" && prompts.includes("excluded"));
    });
  }
  filter.append(available, notable);

  const byText = (a, b) => a.dataset.name.localeCompare(b.dataset.name, "en", { sensitivity: "base" });
  const orders = {
    name: byText,
    category: (a, b) => a.dataset.category.localeCompare(b.dataset.category) || byText(a, b),
    points: (a, b) => b.dataset.points - a.dataset.points || byText(a, b),
  };
  function update() {
    const term = plain(search.value);
    const test = tests.get(filter.value);
    const content = [];
    let group = null;
    rows.sort(orders[sort.value]);
    for (const row of rows) {
      const { name, unit, category } = row.dataset;
      row.hidden = !test(row) || !plain(`${name} ${unit} ${category} ${row.cells[0].textContent}`).includes(term);
      if (sort.value === "category" && !row.hidden && category !== group) {
        group = category;
        const heading = document.createElement("tr");
        const cell = document.createElement("th");
        heading.className = "group";
        cell.colSpan = releases.length + 1;
        cell.textContent = category;
        heading.append(cell);
        content.push(heading);
      }
      content.push(row);
    }
    body.replaceChildren(...content);
    $(".empty").hidden = rows.some(row => !row.hidden);
    for (const head of heads) head.classList.toggle("is-chosen", filter.value === `release ${head.dataset.release}`);
  }
  search.addEventListener("input", update);
  sort.addEventListener("change", update);
  filter.addEventListener("change", update);
  $(".empty button").addEventListener("click", () => { search.value = filter.value = ""; update(); });
  for (const button of $$(".switch button")) {
    button.addEventListener("click", () => {
      table.classList.toggle("is-coverage", button.dataset.view === "coverage");
      for (const other of $$(".switch button")) other.setAttribute("aria-pressed", String(other === button));
    });
  }

  // Every entry keeps its own address, so that a link to one concept opens it directly.
  function show(name, reading = false) {
    if (name !== "about" && !byName.has(name)) return;
    current = name;
    for (const row of rows) {
      row.classList.toggle("is-current", row.dataset.name === name);
      $("a", row).setAttribute("aria-current", String(row.dataset.name === name));
    }
    for (const article of $$("article")) article.hidden = article.id !== name;
    if (location.hash !== `#${name}`) {
      try { history.replaceState(null, "", `#${name}`); }
      catch { /* Some local file viewers restrict history updates. Keep the report usable. */ }
    }
    if (reading) document.body.classList.add("is-reading");
    $(".articles").scrollTop = 0;
    byName.get(name)?.scrollIntoView({ block: "nearest" });
  }
  function step(offset) {
    const list = rows.filter(row => !row.hidden);
    const index = list.indexOf(byName.get(current));
    const next = list[index < 0 ? 0 : Math.min(Math.max(index + offset, 0), list.length - 1)];
    if (next) show(next.dataset.name);
  }
  body.addEventListener("click", event => {
    const row = event.target.closest("tr[data-name]");
    if (!row) return;
    event.preventDefault();
    show(row.dataset.name, true);
  });
  for (const link of $$('a[href="#about"]')) {
    link.addEventListener("click", event => { event.preventDefault(); show("about", true); });
  }
  $(".back").addEventListener("click", () => {
    document.body.classList.remove("is-reading");
    byName.get(current)?.scrollIntoView({ block: "center" });
  });
  document.addEventListener("keydown", event => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.matches("input, select")) {
      if (event.key === "Escape") event.target.blur();
      return;
    }
    const actions = { ArrowDown: () => step(1), ArrowUp: () => step(-1), "/": () => search.focus() };
    if (!actions[event.key]) return;
    event.preventDefault();
    actions[event.key]();
  });

  // Explain a cell on hover
  const tip = $(".tip");
  body.addEventListener("pointermove", event => {
    const cell = event.target.closest("td");
    tip.hidden = !cell || event.pointerType === "touch";
    if (tip.hidden) return;
    const state = $("span", cell)?.textContent
      ?? `${$("b", cell).textContent}% coverage`
        + (cell.classList.contains("is-odd") ? ", distribution differs" : "")
        + (cell.classList.contains("is-partial") ? ", some bins withheld" : "")
        + (cell.classList.contains("is-empty") ? ", no usable results" : "")
        + (cell.classList.contains("is-hidden") ? ", distribution withheld" : "");
    tip.textContent = `${releases[cell.cellIndex - 1]}: ${state}`;
    tip.style.left = `${Math.min(event.clientX + 12, innerWidth - tip.offsetWidth - 8)}px`;
    tip.style.top = `${event.clientY + 16}px`;
  });
  body.addEventListener("pointerleave", () => { tip.hidden = true; });

  function address() {
    try { return decodeURIComponent(location.hash.slice(1)); }
    catch { return ""; }
  }
  update();
  show(byName.has(address()) ? address() : "about", byName.has(address()));
  addEventListener("hashchange", () => show(byName.has(address()) ? address() : "about", true));
})();
