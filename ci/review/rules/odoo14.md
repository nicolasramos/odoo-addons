# Odoo 14 contract

## Blocking

- Python runtime is 3.8: no `match`, no `X | Y` type unions, no builtin generics in
  annotations (`list[str]`), no 3.9+ standard library additions.
- `@api.one` and `@api.multi` were removed in 13. Use a recordset loop.
- Use `with_user()` / `with_company()` instead of `sudo(user)` in new code.
- Batch creation must use `@api.model_create_multi` when the ORM may pass a list.
- `attrs` and `states` are valid in views. `t-raw` is still valid.
- `name_get` is valid; `_compute_display_name` may be used instead.
- `type='product'` marks a storable product; `is_storable` does not exist.
- `_sql_constraints` is the supported way to declare SQL constraints.
- A functional change must bump `version` and add the `CHANGELOG.md` entry in the same
  commit. New modules start at `14.0.1.0.0`.
- A `migrations/<version>/` folder must match the new manifest version.
