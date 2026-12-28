/** @odoo-module **/
import { Component, onMounted, onWillUnmount } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Dialog } from "@web/core/dialog/dialog";

function towerOpenFromMessage(action, ev) {
    if (ev.origin !== window.location.origin) {
        return;
    }
    const data = ev.data || {};
    const model = typeof data.model === "string" ? data.model : "";
    if (!/^[a-z0-9_.]+$/i.test(model)) {
        return;
    }
    if (data.type === "tower_open" && Number.isInteger(data.id)) {
        action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: data.id,
            views: [
                [false, "form"],
            ],
            target: "current",
        });
    } else if (data.type === "tower_open_list") {
        const raw = typeof data.view_mode === "string" && /^[a-z,]+$/.test(data.view_mode) ? data.view_mode : "list,form";
        const views = raw.split(",").filter(Boolean).map((m) => [false, m]);
        action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            domain: Array.isArray(data.domain) ? data.domain : [],
            views,
            view_mode: raw,
            target: "current",
        });
    }
}

export class OdooClawTower extends Component {
    static template = "odooclaw_tower.Tower";
    static props = { "*": true };

    setup() {
        this.action = useService("action");
        const onMessage = (ev) => towerOpenFromMessage(this.action, ev);
        onMounted(() => window.addEventListener("message", onMessage));
        onWillUnmount(() => window.removeEventListener("message", onMessage));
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

    setup() {
        this.action = useService("action");
        const onMessage = (ev) => towerOpenFromMessage(this.action, ev);
        onMounted(() => window.addEventListener("message", onMessage));
        onWillUnmount(() => window.removeEventListener("message", onMessage));
    }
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
