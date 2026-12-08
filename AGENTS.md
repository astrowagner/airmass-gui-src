# AGENTS.md

## Workflow

- When a batch of updates is finished (tests pass, `site/index.html` regenerated
  if the site source changed), commit the work and push to `src`
  (`https://github.com/astrowagner/airmass-gui-src.git`, branch `main`)
  automatically — the user wants finished updates pushed without asking.
- Commit messages: one `Site: ...` sentence, clauses separated by semicolons,
  ending with `; version X.Y.Z`, matching the repo history.

## Keep the static page in sync

- `site/index.html` must equal the build from `site/default_workspace.json`
  (enforced by `tests/test_site.py`); regenerate it with
  `python -m airmass_gui --site --workspace site/default_workspace.json`.
- The page-size budget in `tests/test_sed_models.py` is a running number:
  when a change grows the page past it, raise the cap and append a note to
  the test's docstring explaining what added how many KiB.
