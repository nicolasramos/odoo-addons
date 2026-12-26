/** @odoo-module **/
import { Component } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Dialog } from "@web/core/dialog/dialog";

export class OdooClawTower extends Component {
    static template = "odooclaw_tower.Tower";
    static props = { "*": true };

    setup() {
        this.action = useService("action");
    }

    reload() {
        const frame = document.querySelector(".o_odooclaw_tower_frame");
        if (frame) {
            frame.src = frame.src;
        }
    }

    openInTab() {
        window.open("/odooclaw/tower", "_blank", "noopener");
    }
}

export class OdooClawTowerDialog extends Component {
    static template = "odooclaw_tower.TowerDialog";
    static components = { Dialog };
    static props = { close: Function };
}

export class OdooClawTowerSystray extends Component {
    static template = "odooclaw_tower.Systray";
    static props = {};

    setup() {
        this.dialog = useService("dialog");
    }

    onClick() {
        this.dialog.add(OdooClawTowerDialog, {}, { size: "xl", title: "Torre OdooClaw" });
    }
}

registry.category("actions").add("odooclaw_tower", OdooClawTower);
registry
    .category("systray")
    .add("odooclaw_tower.systray", { Component: OdooClawTowerSystray }, { sequence: 30 });
