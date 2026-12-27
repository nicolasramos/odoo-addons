# OdooClaw Tower

Embeds the one-file OdooClaw tower (3D low-poly office building driven by Odoo data) inside Odoo Discuss.

- Menu **Discuss > La Torre** (`ir.actions.client` tag `odooclaw_tower`) opens the tower full screen.
- A **Torre** button in the systray opens the same tower in a dialog from any screen.
- Route `/odooclaw/tower` (auth=user) serves `static/tower/torre-odooclaw.html`.
- Set system parameter `odooclaw.tower_url` to redirect the route to another host (for example the staging server).

The tower is a self-contained HTML file: regenerate it with the `odooclaw-tower` skill and copy it over
`static/tower/torre-odooclaw.html`.
