# Odoo 18 contract

## Blocking

- Python runtime is 3.11 or 3.12, depending on the image. Do not assume a newer one.
- `attrs` and `states` do not exist in views.
- `name_get` was removed: use `display_name` / `_compute_display_name`.
- `@api.one`, `@api.multi` and `t-raw` do not exist.
- A storable product is declared with `is_storable = True`; the old
  `type='product'` shortcut must not be introduced in new code.
- `groups_id` is still the field name on `res.groups` relations.
- Batch creation must use `@api.model_create_multi` when the ORM may pass a list.
- A functional change must bump `version` and add the `CHANGELOG.md` entry in the same
  commit. New modules start at `18.0.1.0.0`.
- A `migrations/<version>/` folder must match the new manifest version.
