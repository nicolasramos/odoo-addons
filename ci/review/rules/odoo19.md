# Odoo 19 contract

## Blocking

- `groups_id` was renamed to `group_ids` on user and group relations. Old name does not
  resolve.
- `_sql_constraints` is ignored: constraints are declared with `models.Constraint`.
- `odoo.osv` is gone: domains use `fields.Domain`.
- `api.returns` was removed.
- `@api.model_cr_context` is not available.
- `attrs`, `states`, `@api.one`, `@api.multi`, `t-raw` and `name_get` do not exist.
- A storable product is declared with `is_storable = True`.
- Search views do not accept `<group expand="...">`; express it with the field's own
  attributes.
- A functional change must bump `version` and add the `CHANGELOG.md` entry in the same
  commit. New modules start at `19.0.1.0.0`.
- A `migrations/<version>/` folder must match the new manifest version.

## Advisory

- Odoo 19 is recent: if a construct is not covered here, say so instead of assuming it
  works.
