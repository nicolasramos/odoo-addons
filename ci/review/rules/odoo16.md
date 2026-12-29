# Odoo 16 contract

## Blocking

- Python runtime is 3.10. Do not use 3.11+ syntax or standard library additions.
- `@api.one` and `@api.multi` were removed in 13. Use a recordset loop.
- Use `with_user()` / `with_company()` instead of `sudo(user)` in new code.
- Batch creation must use `@api.model_create_multi` when the ORM may pass a list.
- `attrs` and `states` are valid in views until 16.
- `t-raw` was removed in 15: templates must use `t-out`.
- `name_get` is valid but on its way out; new models should compute `display_name`.
- `type='product'` marks a storable product; `is_storable` does not exist.
- A functional change must bump `version` and add the `CHANGELOG.md` entry in the same
  commit. New modules start at `16.0.1.0.0`.
- A `migrations/<version>/` folder must match the new manifest version.
