{
    "name": "OdooClaw AI Bot",
    "version": "16.0.1.2.1",
    "category": "Discuss",
    "summary": "AI assistant integration for Odoo — chat, voice, and proactive assistance",
    "author": "Nicolás Ramos",
    "license": "AGPL-3",
    # The per-app satellites (mail_bot_odooclaw_account, _sale, ...) depend on
    # this module, so this module cannot depend on them: the graph was circular
    # and Odoo refused to install it ("Recursion error in modules
    # dependencies"). They are installed next to it, not under it.
    "depends": ["mail"],
    "data": [
        "security/odooclaw_security.xml",
        "security/ir.model.access.csv",
        "data/odooclaw_audience_data.xml",
        "data/odooclaw_bot_data.xml",
        "data/odooclaw_cron.xml",
        "views/mail_odooclaw_audience_views.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
    "maintainer": "nicolasramos",
    "development_status": "Beta",
}
