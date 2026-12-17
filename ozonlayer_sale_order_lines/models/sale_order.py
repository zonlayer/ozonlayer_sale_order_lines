import io

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

IMPORT_EXPORT_GROUP = "ozonlayer_sale_order_lines.group_import_export_lines"


class SaleOrder(models.Model):
    _inherit = "sale.order"

    can_import_export_lines = fields.Boolean(compute="_compute_can_import_export_lines")

    @api.depends("company_id.allow_sol_import_export")
    @api.depends_context("uid")
    def _compute_can_import_export_lines(self):
        in_group = self.env.user.has_group(IMPORT_EXPORT_GROUP)
        for order in self:
            order.can_import_export_lines = (
                in_group and order.company_id.allow_sol_import_export
            )

    # === ACCESS CHECKS === #

    def _check_can_import_export_lines(self):
        if not self.env.su and not self.env.user.has_group(IMPORT_EXPORT_GROUP):
            raise AccessError(
                self.env._("You are not allowed to import or export the lines of orders.")
            )
        if not all(company.allow_sol_import_export for company in self.company_id):
            raise UserError(
                self.env._("Import & Export Order Lines is disabled in the Sales settings.")
            )

    def _check_can_import_lines(self):
        self.ensure_one()
        self._check_can_import_export_lines()
        self.check_access("write")
        if self.state not in ("draft", "sent") or self.locked:
            raise UserError(self.env._("Lines can only be imported in a quotation."))

    # === ACTION METHODS === #

    def action_import_lines(self):
        self._check_can_import_lines()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Import Lines"),
            "res_model": "sale.order.line.import",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_order_id": self.id, "dialog_size": "extra-large"},
        }

    def action_export_lines(self):
        self.ensure_one()
        self._check_can_import_export_lines()
        return {
            "type": "ir.actions.act_url",
            "url": f"/sale_order_lines/export/{self.id}",
            "target": "self",
        }

    # === EXPORT === #

    def _get_lines_export_table(self):
        """Return the titles and the rows of the exported file."""
        self.ensure_one()
        SaleOrderLine = self.env["sale.order.line"]
        targets = dict(
            self.env["sale.order.line.import.column"]
            ._fields["target"]
            ._description_selection(self.env)
        )
        line_types = dict(SaleOrderLine._fields["display_type"]._description_selection(self.env))
        titles = [*targets.values(), self.env._("Taxes"), self.env._("Subtotal")]
        rows = []
        # Down payments come from invoices: they are not lines to load in another order.
        for line in self.order_line.filtered(lambda line: not line.is_downpayment):
            if line.display_type:
                row = [line_types[line.display_type], "", "", "", line.name or ""]
                row += [""] * (len(targets) + 2 - len(row))
            else:
                product = line.product_id
                row = [
                    targets["product_name"],
                    product.default_code or "",
                    product.barcode or "",
                    product.display_name or "",
                    line.name or "",
                    line.product_uom_qty,
                    line.product_uom_id.name or "",
                    line.price_unit,
                    line.discount,
                    ", ".join(line.tax_ids.mapped("name")),
                    line.price_subtotal,
                ]
            rows.append(row)
        return titles, rows

    def _export_lines_xlsx(self):
        import xlsxwriter  # noqa: PLC0415

        titles, rows = self._get_lines_export_table()
        buffer = io.BytesIO()
        with xlsxwriter.Workbook(buffer, {"in_memory": True}) as workbook:
            sheet = workbook.add_worksheet()
            title_format = workbook.add_format({"bold": True, "bg_color": "#E9ECEF", "bottom": 1})
            text_format = workbook.add_format({"text_wrap": True, "valign": "top"})
            number_format = workbook.add_format({"valign": "top"})
            for column, title in enumerate(titles):
                values = [title, *(str(row[column]) for row in rows)]
                longest = max(len(part) for value in values for part in value.split("\n"))
                sheet.set_column(column, column, min(longest + 2, 60))
                sheet.write_string(0, column, title, title_format)
            for row_index, row in enumerate(rows, start=1):
                for column, value in enumerate(row):
                    if isinstance(value, str):
                        # Never write(): it would turn a text starting with "=" into a formula.
                        if value:
                            sheet.write_string(row_index, column, value, text_format)
                    else:
                        sheet.write_number(row_index, column, value, number_format)
            sheet.freeze_panes(1, 0)
        return buffer.getvalue()
