from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    allow_sol_import_export = fields.Boolean(string="Import & Export Order Lines")
