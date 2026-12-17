import io

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged
from odoo.tools.binary import BinaryBytes

from odoo.addons.ozonlayer_sale_order_lines.wizard.sale_order_line_import import parse_number

IMPORT_EXPORT_GROUP = "ozonlayer_sale_order_lines.group_import_export_lines"


class OrderLinesCommon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.allow_sol_import_export = True
        cls.partner = cls.env["res.partner"].create({"name": "Test Customer"})
        sale_group = "sales_team.group_sale_salesman_all_leads"
        cls.plain_user = new_test_user(cls.env, "ozl_plain", groups=sale_group)
        cls.allowed_user = new_test_user(
            cls.env, "ozl_allowed", groups=f"{sale_group},{IMPORT_EXPORT_GROUP}"
        )
        cls.chair, cls.table = cls.env["product.product"].create([
            {
                "name": "Test Chair",
                "default_code": "OZL-A",
                "barcode": "0594000000001",
                "list_price": 100.0,
                "taxes_id": False,
            },
            {
                "name": "Test Table",
                "default_code": "OZL-B",
                "list_price": 250.0,
                "taxes_id": False,
            },
        ])
        cls.order = (
            cls.env["sale.order"]
            .create({"partner_id": cls.partner.id})
            .with_user(cls.allowed_user)
        )

    def _open(self, content, file_name="lines.csv", order=None, **values):
        order = order or self.order
        if isinstance(content, str):
            content = content.encode()
        action = order.action_import_lines()
        return (
            order.env[action["res_model"]]
            .with_context(**action["context"])
            .create({"file": BinaryBytes(content, file_name), "file_name": file_name, **values})
        )

    def _preview(self, content, file_name="lines.csv", order=None, **values):
        wizard = self._open(content, file_name, order, **values)
        wizard.action_read_columns()
        wizard.action_preview()
        return wizard


@tagged("post_install", "-at_install")
class TestImportLines(OrderLinesCommon):
    def test_parse_number(self):
        for text, expected in [
            ("2", 2), ("1.5", 1.5), ("1,5", 1.5), ("1.234,50", 1234.5), ("1,234.50", 1234.5),
            ("1 234,5", 1234.5), ("1,234,567", 1234567), ("0,125", 0.125), ("10%", 10),
            ("-3", -3), ("1e-05", 0.00001),
        ]:  # fmt: skip
            self.assertEqual(parse_number(text), expected, text)
        for text in ("1,234", "abc", "nan", "inf", "", "1-2", "$5"):
            with self.assertRaises(ValueError, msg=text):
                parse_number(text)

    def test_import_after_existing_lines(self):
        self.order.order_line = [
            Command.create({"product_id": self.table.id, "sequence": sequence})
            for sequence in (10, 15)
        ]
        wizard = self._preview("Code;Qty;Price\nOZL-A;2;\nOZL-B;1,5;99,9\n")
        self.assertEqual((wizard.valid_count, wizard.error_count), (2, 0))
        wizard.action_import()
        self.assertRecordValues(self.order.order_line.sorted()[2:], [
            {"product_id": self.chair.id, "product_uom_qty": 2, "price_unit": 100},
            {"product_id": self.table.id, "product_uom_qty": 1.5, "price_unit": 99.9},
        ])  # fmt: skip

    def test_find_product(self):
        size = self.env["product.attribute"].create({
            "name": "Test Size",
            "value_ids": [Command.create({"name": "S"}), Command.create({"name": "M"})],
        })
        variants = self.env["product.template"].create({
            "name": "Test Lamp",
            "attribute_line_ids": [Command.create({
                "attribute_id": size.id,
                "value_ids": size.value_ids.ids,
            })],
        }).product_variant_ids  # fmt: skip
        names = [
            ("Test Chair", self.chair),
            ("test chair", self.chair),
            ("OZL-B", self.table),
            ("[OZL-B] Anything", self.table),
            (variants[0].display_name, variants[0]),
        ]
        content = "Product;Qty\n" + "".join(f"{name};1\n" for name, _product in names)
        wizard = self._preview(content)
        self.assertFalse(wizard.error_count, wizard.row_ids.mapped("error"))
        for row, (name, product) in zip(wizard.row_ids, names, strict=True):
            self.assertEqual(row.product_id, product, name)

        wizard = self._preview("Product;Qty\nTest Lamp;1\n")
        self.assertIn("Several products", wizard.row_ids.error)
        wizard = self._preview("Barcode;Qty\n0594000000001;1\n")
        self.assertEqual(wizard.row_ids.product_id, self.chair)

    def test_rows_with_errors(self):
        self.table.sale_ok = False
        wizard = self._preview(
            "Code;Qty;UoM\nOZL-A;1;\nMISSING;1;\nOZL-B;1;\nOZL-A;abc;\nOZL-A;;\n"
            "OZL-A;1,234;\nOZL-A;1;kg\n;500;\n"
        )
        self.assertEqual([bool(row.error) for row in wizard.row_ids], [False] + [True] * 7)
        self.assertEqual(wizard.row_ids.mapped("row_number"), list(range(2, 10)))
        with self.assertRaises(UserError):
            wizard.action_import()
        self.assertFalse(self.order.order_line)
        wizard.skip_errors = True
        wizard.action_import()
        self.assertEqual(self.order.order_line.product_id, self.chair)

    def test_columns_are_checked(self):
        wizard = self._open("Foo;Qty\nOZL-A;1\n")
        wizard.action_read_columns()
        with self.assertRaises(UserError):
            wizard.action_preview()
        wizard.column_ids.target = "quantity"
        with self.assertRaises(UserError):
            wizard.action_preview()

    def test_remember_columns(self):
        content = "Art;Pcs\nOZL-A;4\n"
        wizard = self._open(content)
        wizard.action_read_columns()
        self.assertEqual(wizard.column_ids.mapped("target"), [False, False])
        wizard.column_ids[0].target = "default_code"
        wizard.column_ids[1].target = "quantity"
        wizard.remember = "partner"
        wizard.action_preview()
        wizard.action_back()
        wizard.action_preview()
        self.assertEqual(self.env["sale.order.line.import.mapping"].search_count([]), 1)

        # Found again by title, whatever the order of the columns.
        wizard = self._preview("Pcs;Art\n4;OZL-A\n")
        self.assertEqual(wizard.row_ids.product_id, self.chair)
        # Not used for another customer.
        order = self.order.create({"partner_id": self.partner.copy().id})
        wizard = self._open(content, order=order)
        wizard.action_read_columns()
        self.assertEqual(wizard.column_ids.mapped("target"), [False, False])

    def _get_template(self):
        return self.env["sale.order.line.import"].with_user(self.allowed_user).new(
            {"order_id": self.order.id}
        )._get_template_xlsx()  # fmt: skip

    def test_template_can_be_imported(self):
        self.allowed_user.group_ids += self.env.ref("uom.group_uom")
        self.env.ref("base.group_user").implied_ids += self.env.ref(
            "sale.group_discount_per_so_line"
        )
        # The titles are recognized even if other ones are saved for the customer.
        self.env["sale.order.line.import.mapping"].create({
            "partner_id": self.partner.id,
            "column_ids": [
                Command.create({"position": 1, "header": "Art", "target": "default_code"}),
                Command.create({"position": 2, "header": "Quantity", "target": "quantity"}),
            ],
        })
        wizard = self._preview(self._get_template(), "template.xlsx")
        self.assertFalse(wizard.error_count, wizard.row_ids.mapped("error"))
        self.assertEqual(len(wizard.column_ids), 9)
        self.assertTrue(all(wizard.column_ids.mapped("target")))
        wizard.action_import()
        lines = self.order.order_line
        self.assertEqual(
            lines.mapped("display_type"), ["line_section", False, False, "line_note"]
        )
        self.assertEqual(lines.mapped("product_uom_qty"), [0, 2, 1, 0])
        self.assertEqual(lines[2].discount, 10)

    def test_template_without_products_or_options(self):
        self.env["product.product"].search([]).sale_ok = False
        self.allowed_user.group_ids -= self.env.ref("uom.group_uom")
        wizard = self._preview(self._get_template(), "template.xlsx")
        self.assertNotIn("uom", wizard.column_ids.mapped("target"))
        self.assertEqual([bool(row.error) for row in wizard.row_ids], [False, True, True, False])

    def test_file_without_titles(self):
        wizard = self._open("OZL-A;3\nOZL-B;1\n", has_header=False)
        wizard.action_read_columns()
        wizard.column_ids[0].target = "default_code"
        wizard.column_ids[1].target = "quantity"
        wizard.action_preview()
        self.assertEqual(wizard.valid_count, 2)

    def test_unreadable_file(self):
        with self.assertRaises(UserError):
            self._open("Code;Qty\n").action_read_columns()
        with self.assertRaises(UserError):
            self._open("").action_read_columns()
        with self.assertRaises(UserError):
            self._open(b"PK\x03\x04broken", "lines.xlsx").action_read_columns()

    def test_setting_group_and_state_are_required(self):
        order = self.order.with_user(self.plain_user)
        self.assertFalse(order.can_import_export_lines)
        for method in (order.action_import_lines, order.action_export_lines):
            with self.assertRaises(AccessError):
                method()
        with self.assertRaises(AccessError):
            order.env["sale.order.line.import"].create({"order_id": order.id})

        wizard = self._preview("Code;Qty\nOZL-A;1\n")
        self.order.order_line = [Command.create({"product_id": self.chair.id})]
        self.order.action_confirm()
        with self.assertRaises(UserError):
            wizard.action_import()
        with self.assertRaises(UserError):
            self.order.action_import_lines()
        self.order.action_export_lines()
        self.company.allow_sol_import_export = False
        with self.assertRaises(UserError):
            self.order.action_export_lines()


@tagged("post_install", "-at_install")
class TestExportLines(OrderLinesCommon, HttpCase):
    def _read(self, content):
        import openpyxl  # noqa: PLC0415

        sheet = openpyxl.load_workbook(io.BytesIO(content)).active
        return [list(row) for row in sheet.iter_rows(values_only=True)]

    def _fill_order(self):
        self.order.order_line = [
            Command.create({"display_type": "line_section", "name": "Office", "sequence": 1}),
            Command.create({
                "product_id": self.chair.id,
                "name": "=1+1",
                "product_uom_qty": 2.5,
                "price_unit": 80.5,
                "sequence": 2,
            }),
            Command.create({"display_type": "line_note", "name": "Two\nlines", "sequence": 3}),
            Command.create({"product_id": self.table.id, "sequence": 4}),
            Command.create({"name": "Free text", "price_unit": 5, "sequence": 5}),
        ]

    def test_exported_file(self):
        self._fill_order()
        rows = self._read(self.order._export_lines_xlsx())
        self.assertEqual(rows[0][:4], ["Line Type", "Internal Reference", "Barcode", "Product"])
        self.assertEqual(
            rows[2],
            ["Product", "OZL-A", "0594000000001", "[OZL-A] Test Chair", "=1+1", 2.5,
             self.chair.uom_id.name, 80.5, 0, None, 201.25],
        )  # fmt: skip

    def test_exported_file_can_be_imported(self):
        self._fill_order()
        new_order = self.order.create({"partner_id": self.partner.id})
        self._preview(
            self.order._export_lines_xlsx(), "lines.xlsx", order=new_order
        ).action_import()
        names = ["display_type", "product_id", "name", "product_uom_qty", "price_unit"]
        self.assertEqual(
            [[line[name] for name in names] for line in new_order.order_line],
            [[line[name] for name in names] for line in self.order.order_line],
        )

    def test_download(self):
        self._fill_order()
        url = self.order.action_export_lines()["url"]
        self.authenticate("ozl_allowed", "ozl_allowed")
        response = self.url_open(url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(".xlsx", response.headers["Content-Disposition"])
        self.assertEqual(len(self._read(response.content)), 6)
        template_url = self._open("Code;Qty\n").action_download_template()["url"]
        response = self.url_open(template_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(".xlsx", response.headers["Content-Disposition"])
        self.assertEqual(len(self._read(response.content)), 5)
        self.authenticate("ozl_plain", "ozl_plain")
        self.assertEqual(self.url_open(url).status_code, 403)
        self.assertEqual(self.url_open(template_url).status_code, 403)
