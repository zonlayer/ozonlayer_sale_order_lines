from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    allow_sol_import_export = fields.Boolean(
        related="company_id.allow_sol_import_export", readonly=False
    )
