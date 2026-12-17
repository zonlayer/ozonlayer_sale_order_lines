from odoo.http import Controller, request, route
from odoo.http.stream import content_disposition


class SaleOrderLinesController(Controller):
    @route(
        "/sale_order_lines/export/<int:order_id>",
        type="http",
        auth="user",
        methods=["GET"],
        readonly=True,
    )
    def export_lines(self, order_id):
        order = self._get_order(order_id)
        order._check_can_import_export_lines()
        return self._make_xlsx_response(
            order._export_lines_xlsx(), order.env._("%s - Lines", order.name)
        )

    @route(
        "/sale_order_lines/template/<int:order_id>",
        type="http",
        auth="user",
        methods=["GET"],
        readonly=True,
    )
    def download_template(self, order_id):
        order = self._get_order(order_id)
        order._check_can_import_lines()
        wizard = order.env["sale.order.line.import"].new({"order_id": order.id})
        return self._make_xlsx_response(
            wizard._get_template_xlsx(), order.env._("Order Lines Import Template")
        )

    def _get_order(self, order_id):
        order = request.env["sale.order"].browse(order_id).exists()
        if not order:
            raise request.not_found()
        order.check_access("read")
        return order

    def _make_xlsx_response(self, content, filename):
        return request.make_response(
            content,
            headers=[
                (
                    "Content-Type",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
                ("Content-Disposition", content_disposition(f"{filename}.xlsx")),
            ],
        )
