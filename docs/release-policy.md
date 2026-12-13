# Release policy

The Odoo addon repository and the runtime repository have separate release rhythms.

## Odoo addons

Odoo addons use Odoo-style versions in each `__manifest__.py`:

```text
<serie>.<major>.<minor>.<patch>
```

`<serie>` is the Odoo version of the branch: `16.0`, `17.0`, `18.0`, `19.0`
or `20.0`. Each branch carries its own serie; versions are never mixed across
branches.

Use this when the change depends on the Odoo APIs of the branch's serie, Odoo
data migrations, XML views, model fields, security, or addon behavior.

## Runtime

The runtime uses semantic versioning:

```text
<major>.<minor>.<patch>
```

Use this when the change affects daemon behavior, installers, service integration, CLI execution, or runtime protocol handling.

## Compatibility policy

Document compatibility in both repositories.

Example:

| Addon version | Runtime version | Notes |
| --- | --- | --- |
| `<serie>.<major>.<minor>.<patch>` | `>=0.1.0 <0.2.0` | One row per addon/runtime pair actually released. |

## Release checklist

Before publishing an addon release:

- [ ] Static validation passes.
- [ ] Odoo install/upgrade passes on the branch's serie.
- [ ] Odoo tests pass.
- [ ] Runtime compatibility is documented.
- [ ] README and docs are updated.

Before publishing a runtime release:

- [ ] Smoke tests pass.
- [ ] Linux manual run is validated.
- [ ] macOS manual run is validated.
- [ ] Windows manual run is validated.
- [ ] Service/daemon installation docs are current.
- [ ] Addon compatibility is documented.
