# Odoo 11 contract

## Blocking

- Python runtime is 2.7 or 3.5: no f-strings, no `pathlib` assumptions, no syntax newer
  than the pinned interpreter. Verify the interpreter before reporting.
- `with_user`, `with_company`, `@api.model_create_multi`, `create()` with a list of dicts,
  `filtered_domain`, `env.company`, `env.companies`, `env.su`, `flush()` and OWL do not
  exist in Odoo 11. Use `sudo(user)`, one dict per `create` and `invalidate_cache`.
- `@api.one` and `@api.multi` are deprecated. Do not introduce them.
- `attrs` and `states` are valid in views.
- A functional change must bump `version` in `__manifest__.py` and add the matching
  `CHANGELOG.md` entry in the same commit. New modules start at `11.0.1.0.0`.
- A `migrations/<version>/` folder must match the new manifest version.
