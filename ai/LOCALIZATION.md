# PersisTag — Localization with Crowdin

## Overview

PersisTag uses **GNU gettext** (via `babel`) for backend Python strings and **JSON locale files** for the future Stage 3 UI. Crowdin manages translation workflows for both.

---

## Backend: Python / FastAPI

### Library choice: `babel` + `gettext`

`babel` is the standard Python i18n toolkit. It provides:
- `pybabel extract` — scans source for translatable strings
- `pybabel init/update` — manages `.po` files per language
- `pybabel compile` — compiles `.po` → `.mo` (binary, loaded at runtime)

The runtime uses Python's built-in `gettext` module. No runtime dependency on `babel` itself.

### Directory layout

```
locales/
  persistag.pot          ← source template (committed, auto-generated)
  fr/LC_MESSAGES/
    persistag.po         ← French source (managed by Crowdin)
    persistag.mo         ← compiled binary (gitignored, built at deploy)
  de/LC_MESSAGES/
    persistag.po
    persistag.mo
babel.cfg                  ← pybabel extraction config
```

### Marking strings for translation

```python
from persistag.i18n import gettext as _

raise HTTPException(status_code=404, detail=_("Memory not found"))
```

The `_()` alias is what `pybabel extract` scans for.

### `babel.cfg`

```ini
[python: src/**.py]
encoding = utf-8
```

### Commands

```bash
# Extract all translatable strings into the .pot source template
uv run pybabel extract -F babel.cfg -k _ -o locales/persistag.pot src/

# Initialize a new language (first time only)
uv run pybabel init -l fr -i locales/persistag.pot -d locales -D persistag

# After source strings change — update all existing .po files
uv run pybabel update -i locales/persistag.pot -d locales -D persistag

# Compile .po → .mo (run at build time, not committed)
uv run pybabel compile -d locales -D persistag
```

### Runtime locale selection

A FastAPI dependency reads `Accept-Language` from the request and installs the appropriate `gettext` translation. English (the source language) is always the fallback.

```python
# src/persistag/i18n.py  (to be implemented)
import gettext as _gettext
import functools
from pathlib import Path

LOCALES_DIR = Path(__file__).parent.parent.parent / "locales"

@functools.lru_cache(maxsize=16)
def _get_translation(lang: str) -> _gettext.NullTranslations:
    try:
        return _gettext.translation("persistag", localedir=LOCALES_DIR, languages=[lang])
    except FileNotFoundError:
        return _gettext.NullTranslations()

def gettext(message: str, lang: str = "en") -> str:
    return _get_translation(lang).gettext(message)
```

---

## Frontend: Stage 3 UI

JSON locale files, one per language:

```
src/apps/web-ui/locales/
  en.json    ← source (committed)
  fr.json    ← managed by Crowdin
  de.json
```

Format:
```json
{
  "memories.empty": "No memories found",
  "tags.create": "Create tag",
  "errors.not_found": "Not found"
}
```

---

## Crowdin Configuration

`crowdin.yml` at the project root:

```yaml
project_id_env: CROWDIN_PROJECT_ID
api_token_env: CROWDIN_TOKEN
base_path: .
base_url: https://api.crowdin.com

files:
  # Backend Python strings
  - source: /locales/persistag.pot
    translation: /locales/%two_letters_code%/LC_MESSAGES/persistag.po
    type: gettext

  # Stage 3 UI strings (add when the web UI locale directory exists)
  # - source: /src/apps/web-ui/locales/en.json
  #   translation: /src/apps/web-ui/locales/%two_letters_code%.json
  #   type: json
```

### GitHub integration

Enable the Crowdin GitHub integration in the Crowdin project settings. It will:
1. Open PRs with new translations when translators complete a language
2. Auto-sync when `locales/persistag.pot` changes on `master`

The `crowdin.yml` file is what the integration reads.

---

## Build / Docker

Add to `Dockerfile` after `uv sync`:

```dockerfile
RUN uv run pybabel compile -d locales -D persistag
```

The `.mo` files are compiled at image build time and never committed.

---

## `.gitignore` additions

```
locales/**/LC_MESSAGES/*.mo
```

---

## Dependency

Add `babel` to dev dependencies (extraction is a dev/build task; runtime uses stdlib `gettext`):

```toml
# pyproject.toml
[project.optional-dependencies]
dev = [
    ...
    "babel>=2.16",
]
```
