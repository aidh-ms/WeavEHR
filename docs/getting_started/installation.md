# Installation

WeavEHR needs **Python 3.13 or newer**. It runs on Linux, macOS and Windows
and processes local files without a database service.

## Install from PyPI

Install into a Python environment with Python 3.13 or newer:

```bash
pip install weavehr
```

This installs the [latest release](https://pypi.org/project/weavehr/), including
the bundled dataset and concept configurations. They load automatically when
a step is created. Run scripts with `python` from the same environment.

For live progress in a terminal run `python -m pip install 'weavehr[progress]'`.
The [synthetic tutorial](basic_usage.md) uses the current checkout. Install
that revision with `python -m pip install .` in the repository root to keep
the API, project layout and examples together.

## Check it works

```bash
python -c "from weavehr import WeavEHRProject, load_configs, scan_events; print('ready')"
```

## Pin a version for a study

Pin the package release or commit and record the dependency versions alongside
the study's configurations. To install a specific commit, replace `COMMIT_SHA`
with its full revision:

```bash
pip install "weavehr @ git+https://github.com/aidh-ms/WeavEHR.git@COMMIT_SHA"
```

Use the documentation and example files from the same revision when pinning
a commit. A release may not include configurations recently added to `main`;
check the [dataset reference](../reference/datasets.md) for the installed revision.

Installing needs internet access; running does not. On an air-gapped system,
build the environment where you have access and move it, together with the
data, through whatever process your institution approves.

Next: [run the synthetic tutorial](basic_usage.md), or go straight to
[your own dataset](../guides/run-dataset.md). To edit the package or run its tests
and documentation build, use the [development setup](contributing.md).
