"""Generate a mapping matrix from the catalogue registry and a synthetic distribution example."""

import os
import re
import subprocess
import sys
from html import escape
from pathlib import Path

import mkdocs_gen_files
import yaml

from weavehr import concept_config_registry
from weavehr.config.inheritance import resolve_version_chain

ROOT = Path(__file__).resolve().parents[2]
CONFIGS = ROOT / "configs"
REVISION = os.getenv("GITHUB_SHA", "")
REF = REVISION if re.fullmatch(r"[a-f0-9]{40}", REVISION) else "main"
REPO = f"https://github.com/aidh-ms/WeavEHR/blob/{REF}/"
ICU = {
    "aumc": "AUMCdb",
    "eicu-crd": "eICU",
    "hirid": "HiRID",
    "mimic-iii": "MIMIC-III",
    "mimic-iv": "MIMIC-IV",
    "nwicu": "NWICU",
    "sic": "SICdb",
}


def matrix() -> str:
    """Show one column per ICU source. Resolve the latest numeric release and all inherited mapping layers."""
    concepts = sorted(concept_config_registry.values(), key=lambda c: c.name.lower())
    if not concepts:
        raise ValueError("Generate the concept catalogue first")
    paths = {yaml.safe_load(p.read_text())["name"]: p for p in (CONFIGS / "concepts").rglob("*.yml")}
    chains = {}
    parts = [
        '<div class="weave-map"><label>Filter by concept or unit'
        '<input type="search" autocomplete="off" placeholder="e.g. heart rate or mmol/L"></label>'
        '<output aria-live="polite"></output><div class="weave-scroll"><table class="weave-matrix">'
        '<thead><tr><th scope="col">Concept</th>'
    ]
    for dataset, label in ICU.items():
        versions = [p for p in (CONFIGS / "datasets" / dataset).glob("*") if p.is_dir()]
        if versions:
            latest = max(versions, key=lambda p: tuple(map(int, p.name.split("."))))
            chains[dataset, latest.name] = resolve_version_chain(latest)
            parts.append(f'<th scope="col">{label}<br>{escape(latest.name)}</th>')
    parts.append("</tr></thead><tbody>")
    for concept in concepts:
        name = concept.name
        unit = f"<br><small>{escape(concept.unit)}</small>" if concept.unit else ""
        url = REPO + paths[name].relative_to(ROOT).as_posix()
        parts.append(f'<tr><th scope="row"><a href="{escape(url)}">{escape(name.replace("_", " "))}</a>{unit}</th>')
        mapped = {(m.dataset, m.version) for m in concept.dataset_concepts if m.type != "simple" or m.mappings}
        for key, chain in chains.items():
            links = []
            if key in mapped:
                for folder in chain:
                    path = folder / "mappings" / f"{name}.yml"
                    if path.is_file():
                        url = REPO + path.relative_to(ROOT).as_posix()
                        label = f"{name} in {ICU[key[0]]} {key[1]}, mapping layer {folder.parent.name} {folder.name}"
                        links.append(f'<a href="{escape(url)}" aria-label="{escape(label)}">✓</a>')
                if not links:
                    raise ValueError(f"No YAML for configured mapping {name} in {key}")
            parts.append("<td>" + ("".join(links) or "—") + "</td>")
        parts.append("</tr>")
    parts.append("</tbody></table></div></div>")
    return "".join(parts)


# Only the synthetic calculation runs during a documentation build.
demo = subprocess.check_output([sys.executable, str(ROOT / "scripts/concept_distributions.py"), "--demo"], text=True)
with mkdocs_gen_files.open("reference/distributions.md", "w") as page:
    page.write(
        """# Concept distributions

The examples use **synthetic data**. The [mapping matrix](#icu-mappings) below uses the
actual WeavEHR configurations. No patient-derived statistics are published here.

## Compare two simulated cohorts

Each subject contributes their first usable value. **Coverage** is the share of
subjects with a usable value. **Repeated** is the share of measured subjects with
at least two usable values.

Under **Effect of limits**, **Flagged** counts subjects who lost at least one
measurement, **Values excluded** counts the measurements removed, and
**Subjects lost** counts subjects who lost every measurement for that concept.
All three are percentages. Open **Heart rate** to see a simulated case where
limits excluded every value in Example B.

"""
        + demo
        + """
The solid part of each bar ends at the lower edge of a five-percentage-point band among measured
subjects. The pale cap ends at its upper edge.
Intervals include their lower edge and exclude their upper edge. In the ionised
calcium example, two bins in Example B carry an asterisk. They hide small groups
and prevent subtraction. Other bins keep the same denominator and boundaries.
To check every mapped concept in your own completed projects,
[run a restricted review](../contributing/distributions.md). The offline report
uses first values, peak AKI stages, configured categories or event counts depending on the mapping.

## ICU mappings

Each column uses the newest configured release of an ICU database. Select a concept
to inspect its definition or a check mark to inspect its mapping layers. A dash means
the mapping is absent or empty. A mapping alone says nothing about how many usable
values a cohort contains. See the [full catalogue](concepts.md) for other releases
and modalities.

"""
        + matrix()
        + """
<script>
(() => {
  const panel = document.querySelector(".weave-map");
  const input = panel.querySelector("input");
  const rows = [...panel.querySelectorAll("tbody tr")];
  const normalise = text => text.replaceAll("_", " ").toLowerCase().trim();
  function filter() {
    const term = normalise(input.value);
    let matches = 0;
    for (const row of rows) {
      row.hidden = !normalise(row.cells[0].textContent).includes(term);
      if (!row.hidden) matches++;
    }
    panel.querySelector("output").textContent = matches + " of " + rows.length + " concepts";
  }
  input.addEventListener("input", filter);
  filter();
})();
</script>
"""
    )
mkdocs_gen_files.set_edit_path("reference/distributions.md", "scripts/gen_distributions.py")
