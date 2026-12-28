{
    "name": "OdooClaw Tower",
    "version": "18.0.1.0.20",
    "category": "Discuss",
    "summary": "Embed the OdooClaw 3D tower inside Discuss",
    "author": "Nicolás Ramos",
    "license": "AGPL-3",
    "depends": ["mail", "web"],
    "data": [
        "security/ir.model.access.csv",
        "views/tower_views.xml",
        "views/tower_admin_views.xml",
        "data/tower_config_data.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "odooclaw_tower/static/src/xml/tower.xml",
            "odooclaw_tower/static/src/js/tower.js",
            "odooclaw_tower/static/src/scss/tower.scss",
        ],
    },
    "installable": True,
    "application": False,
    "auto_install": False,
}
