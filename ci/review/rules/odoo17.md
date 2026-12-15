# Odoo 17 contract

## Blocking

- Python runtime is 3.11.
- `attrs` and `states` were removed from views: use `invisible`, `readonly` and
  `required` with domain expressions directly on the field. A view that still carries
  `attrs=` or `states=` does not work in 17.
- `@api.one`, `@api.multi` and `t-raw` do not exist.
- Use `with_user()` / `with_company()` instead of `sudo(user)` in new code.
- Batch creation must use `@api.model_create_multi` when the ORM may pass a list.
- `name_get` is deprecated: new code computes `display_name`.
- A functional change must bump `version` and add the `CHANGELOG.md` entry in the same
  commit. New modules start at `17.0.1.0.0`.
- A `migrations/<version>/` folder must match the new manifest version.
