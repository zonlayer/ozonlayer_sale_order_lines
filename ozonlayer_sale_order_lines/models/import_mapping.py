from odoo import api, fields, models

# What a file column can hold. The labels are also the column titles of the exported
# file, so that an exported file is recognized as is when it is imported.
IMPORT_TARGETS = [
    ("line_type", "Line Type"),
    ("default_code", "Internal Reference"),
    ("barcode", "Barcode"),
    ("product_name", "Product"),
    ("description", "Description"),
    ("quantity", "Quantity"),
    ("uom", "Unit of Measure"),
    ("price_unit", "Unit Price"),
    ("discount", "Discount (%)"),
]


class SaleOrderLineImportMapping(models.Model):
    """Column layout of the files of one customer, or of all the customers."""

    _name = "sale.order.line.import.mapping"
    _description = "Order Lines Import Mapping"
    _order = "partner_id, id"
    _check_company_auto = True

    partner_id = fields.Many2one(
        "res.partner",
        string="Customer",
        check_company=True,
        ondelete="cascade",
        index=True,
        help="Leave empty to use these columns for every customer without their own.",
    )
    company_id = fields.Many2one(
        "res.company", required=True, default=lambda self: self.env.company
    )
    has_header = fields.Boolean(string="First Row Holds Titles", default=True)
    column_ids = fields.One2many(
        "sale.order.line.import.mapping.column", "mapping_id", string="Columns", copy=True
    )

    @api.depends("partner_id")
    def _compute_display_name(self):
        for mapping in self:
            mapping.display_name = mapping.partner_id.display_name or self.env._("All customers")

    @api.model
    def _find(self, company, partner):
        """Return the mapping saved for exactly this customer (or for all, without one)."""
        return self.search(
            [("company_id", "=", company.id), ("partner_id", "=", partner.id)], limit=1
        )

    @api.model
    def _find_for_order(self, order):
        """Return the mapping of the customer of the order, or else the general one."""
        partner = order.partner_id.commercial_partner_id
        return self._find(order.company_id, partner) or self._find(
            order.company_id, self.env["res.partner"]
        )


class SaleOrderLineImportMappingColumn(models.Model):
    _name = "sale.order.line.import.mapping.column"
    _description = "Order Lines Import Mapping Column"
    _order = "mapping_id, position, id"

    mapping_id = fields.Many2one(
        "sale.order.line.import.mapping", required=True, ondelete="cascade", index=True
    )
    position = fields.Integer(string="Column", required=True)
    header = fields.Char(string="Title")
    target = fields.Selection(IMPORT_TARGETS, string="Import As", required=True)
