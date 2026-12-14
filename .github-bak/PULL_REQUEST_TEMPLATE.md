## What this changes

<!-- One change per pull request. Link the issue it was discussed in. -->

## How it was tested

<!-- The test you added or changed, and anything you checked by hand. -->

## Checklist

- [ ] `uv run pyflakes src tests` prints nothing and `uv run pytest -q` passes
- [ ] A line under "Unreleased" in `CHANGELOG.md`
- [ ] No change to what the model sees (prompt, tool descriptions, status line, notes), or benchmark evidence is attached
- [ ] `src/freehand/runtime/` still uses only the standard library and imports on Python 3.9
