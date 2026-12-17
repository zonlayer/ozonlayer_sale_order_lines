import io
import os
import re
from collections import defaultdict

from odoo import Command, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.tools.binary import BinaryBytes
from odoo.tools.sql import escape_like_value

from ..models.import_mapping import IMPORT_TARGETS

PRODUCT_TARGETS = ("default_code", "barcode", "product_name")

# Usual column titles, on top of the labels of the targets (lower case).
COLUMN_TITLES = {
    "default_code": [
        "reference", "ref", "ref.", "code", "product code", "item code", "sku", "default code",
        "part number",
    ],
    "barcode": ["ean", "ean13", "upc", "gtin"],
    "product_name": ["product name", "item", "name"],
    "quantity": ["qty", "ordered quantity", "ordered qty"],
    "uom": ["uom", "unit", "units"],
    "price_unit": ["price", "price unit"],
    "discount": ["discount", "disc", "disc.", "disc.%", "discount %"],
}  # fmt: skip


def parse_number(text):
    """Convert a number written with a decimal point or a decimal comma.

    :raise ValueError: if it is not a number, or if it can be read in two ways: "1,234" is
        1.234 with a decimal comma, and 1234 with a thousands separator.
    """
    number = re.sub(r"[\s']", "", text).removesuffix("%")
    commas, points = number.count(","), number.count(".")
    if commas and points:
        thousands = "," if number.rindex(".") > number.rindex(",") else "."
        number = number.replace(thousands, "").replace(",", ".")
    elif commas == 1:
        if re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}", number):
            raise ValueError(text)
        number = number.replace(",", ".")
    elif commas > 1 or points > 1:
        number = number.replace(",", "").replace(".", "")
    if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d{1,2})?", number, re.IGNORECASE):
        raise ValueError(text)
    return float(number)


class SaleOrderLineImport(models.TransientModel):
    _name = "sale.order.line.import"
    _description = "Import Order Lines"

    order_id = fields.Many2one("sale.order", required=True, readonly=True, ondelete="cascade")
    state = fields.Selection(
        [("file", "File"), ("columns", "Columns"), ("preview", "Preview")],
        required=True,
        default="file",
    )
    file = fields.Binary(attachment=False)
    file_name = fields.Char()
    has_header = fields.Boolean(string="First Row Holds Titles", default=True)
    separator = fields.Selection(
        [
            ("auto", "Detect"),
            (",", "Comma"),
            (";", "Semicolon"),
            ("\t", "Tab"),
            ("|", "Vertical bar"),
        ],
        required=True,
        default="auto",
        help="How the columns are separated in a CSV or TXT file.",
    )
    column_ids = fields.One2many("sale.order.line.import.column", "import_id", string="Columns")
    row_ids = fields.One2many("sale.order.line.import.row", "import_id", string="Rows")
    remember = fields.Selection(
        [("partner", "For this customer"), ("all", "For all customers")],
        string="Remember These Columns",
    )
    skip_errors = fields.Boolean(string="Skip the rows with errors")
    valid_count = fields.Integer(compute="_compute_counts")
    error_count = fields.Integer(compute="_compute_counts")
    has_price_unit = fields.Boolean(compute="_compute_mapped_columns")
    has_discount = fields.Boolean(compute="_compute_mapped_columns")

    @api.depends("row_ids.error")
    def _compute_counts(self):
        for wizard in self:
            wizard.error_count = len(wizard.row_ids.filtered("error"))
            wizard.valid_count = len(wizard.row_ids) - wizard.error_count

    @api.depends("column_ids.target")
    def _compute_mapped_columns(self):
        for wizard in self:
            targets = set(wizard.column_ids.mapped("target"))
            wizard.has_price_unit = "price_unit" in targets
            wizard.has_discount = "discount" in targets

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        if defaults.get("order_id"):
            order = self.env["sale.order"].browse(defaults["order_id"])
            mapping = self.env["sale.order.line.import.mapping"]._find_for_order(order)
            if mapping:
                defaults["has_header"] = mapping.has_header
        return defaults

    def _reopen(self):
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Import Lines"),
            "res_model": self._name,
            "res_id": self.id,
            "views": [(False, "form")],
            "target": "new",
            "context": {"dialog_size": "extra-large"},
        }

    # === TEMPLATE === #

    def action_download_template(self):
        self.ensure_one()
        self.order_id._check_can_import_lines()
        return {
            "type": "ir.actions.act_url",
            "url": f"/sale_order_lines/template/{self.order_id.id}",
            "target": "self",  # a download: the window stays open
        }

    def _get_template_columns(self):
        """Return {target: (title, is it required, how to fill it)}, in the order of the file."""
        _ = self.env._
        one_of_three = _("One of these three")
        details = {
            "line_type": (
                _("No"),
                _("Product, Section, Subsection or Note. Empty means Product."),
            ),
            "default_code": (one_of_three, _("The internal reference of the product.")),
            "barcode": (one_of_three, _("The barcode of the product.")),
            "product_name": (
                one_of_three,
                _("The name of the product. Add the variant if there are several: Desk (White)."),
            ),
            "description": (
                _("For sections and notes"),
                _("The text of the line. Empty means the usual description of the product."),
            ),
            "quantity": (_("Yes, for products"), _("A number, such as 2 or 1.5.")),
            "uom": (_("No"), _("The name of the unit. Empty means the unit of the product.")),
            "price_unit": (
                _("No"),
                _("The price of one unit, without currency. Empty means the pricelist price."),
            ),
            "discount": (_("No"), _("A percentage from 0 to 100: write 10 for 10%.")),
        }
        if not self._is_discount_enabled():
            del details["discount"]
        if not self.env.user.has_group("uom.group_uom"):
            del details["uom"]
        labels = self._get_target_labels()
        return {target: (labels[target], *detail) for target, detail in details.items()}

    def _get_template_products(self):
        """Return a product to find by reference, and another one to find by name.

        Only products that the import finds without doubt are returned, so that the examples can
        be imported as they are. Either one can be empty.
        """
        Product = self.env["product.product"]
        products = Product.search(
            Domain("sale_ok", "=", True)
            & Domain("type", "!=", "combo")
            & Domain(Product._check_company_domain(self.order_id.company_id)),
            limit=50,
        )
        names = {
            product: product.with_context(display_default_code=False).display_name
            for product in products
        }
        found = self._find_products([
            *({"default_code": product.default_code} for product in products),
            *({"product_name": name} for name in names.values()),
        ])
        by_code = products.filtered(
            lambda product: (
                product.default_code and found["default_code", product.default_code] == product
            )
        )[:1]
        by_name = products.filtered(
            lambda product: found["product_name", names[product]] == product
        )
        return by_code, (by_name - by_code)[:1] or by_name[:1]

    def _get_template_rows(self):
        """Return the example rows, as {target: value}."""
        _ = self.env._
        line_types = dict(
            self.env["sale.order.line"]._fields["display_type"]._description_selection(self.env)
        )
        product_type = self._get_target_labels()["product_name"]
        by_code, by_name = self._get_template_products()
        return [
            {
                "line_type": line_types["line_section"],
                "description": _("Example: a section title"),
            },
            {
                "line_type": product_type,
                "default_code": by_code.default_code or "REF-001",
                "quantity": 2,
            },
            {
                "line_type": product_type,
                "product_name": by_name.with_context(display_default_code=False).display_name
                or _("Name of your product"),
                "description": _("Example: your own description and price"),
                "quantity": 1,
                "uom": by_name.uom_id.name,
                "price_unit": by_name.list_price or 100,
                "discount": 10,
            },
            {
                "line_type": line_types["line_note"],
                "description": _("Example: a note for the customer"),
            },
        ]

    def _get_template_xlsx(self):
        """Return a file to fill in: examples on the first sheet, explanations on the second."""
        import xlsxwriter  # noqa: PLC0415

        _ = self.env._
        columns = self._get_template_columns()
        buffer = io.BytesIO()
        with xlsxwriter.Workbook(buffer, {"in_memory": True}) as workbook:
            title = workbook.add_format({"bold": True, "bg_color": "#E9ECEF", "bottom": 1})
            key_title = workbook.add_format({"bold": True, "bg_color": "#FFE8A3", "bottom": 1})
            bold = workbook.add_format({"bold": True, "valign": "top"})
            wrapped = workbook.add_format({"text_wrap": True, "valign": "top"})
            # Without the text format, a spreadsheet drops the leading zeros of the codes.
            as_text = workbook.add_format({"num_format": "@"})

            # Only the first sheet is imported: it must stay the one with the lines.
            lines = workbook.add_worksheet(_("Lines")[:31])
            rows = self._get_template_rows()
            widths = {"product_name": 32, "description": 44, "default_code": 20, "barcode": 20}
            for index, (target, (label, _required, _help)) in enumerate(columns.items()):
                is_text = target in ("default_code", "barcode")
                lines.set_column(index, index, widths.get(target, 16), as_text if is_text else None)
                is_key = target in (*PRODUCT_TARGETS, "quantity")
                lines.write_string(0, index, label, key_title if is_key else title)
                for row_index, row in enumerate(rows, start=1):
                    value = row.get(target)
                    if isinstance(value, str) and value:
                        # Never write(): it would turn a text starting with "=" into a formula.
                        lines.write_string(row_index, index, value, as_text if is_text else None)
                    elif value:
                        lines.write_number(row_index, index, value)
            lines.data_validation(
                1,
                list(columns).index("line_type"),
                5000,
                list(columns).index("line_type"),
                {"validate": "list", "source": self._get_template_line_types()},
            )
            lines.freeze_panes(1, 0)

            help_sheet = workbook.add_worksheet(_("Instructions")[:31])
            help_sheet.set_column(0, 0, 24)
            help_sheet.set_column(1, 1, 24)
            help_sheet.set_column(2, 2, 80)
            for index, label in enumerate([_("Column"), _("Required"), _("How to fill it")]):
                help_sheet.write_string(0, index, label, title)
            for row_index, (label, required, text) in enumerate(columns.values(), start=1):
                help_sheet.write_string(row_index, 0, label, bold)
                help_sheet.write_string(row_index, 1, required, wrapped)
                help_sheet.write_string(row_index, 2, text, wrapped)
            notes = [
                _("Replace the example rows of the first sheet with your own lines."),
                _("Keep the titles in the first row. The titles in yellow find the product and its quantity."),
                _("You can delete the columns that you do not need, or change their order."),
                _("Write numbers without thousands separators: 1234.5"),
                _("Nothing is added to the quotation before you have checked the preview."),
            ]  # fmt: skip
            first_row = len(columns) + 2
            help_sheet.write_string(first_row, 0, _("Good to know"), bold)
            for row_index, note in enumerate(notes, start=first_row):
                help_sheet.merge_range(row_index, 1, row_index, 2, "", wrapped)
                help_sheet.write_string(row_index, 1, note, wrapped)
        return buffer.getvalue()

    def _get_template_line_types(self):
        field = self.env["sale.order.line"]._fields["display_type"]
        return [
            self._get_target_labels()["product_name"],
            *dict(field._description_selection(self.env)).values(),
        ]

    # === STEP 1: FILE === #

    def _read_file(self):
        """Return the titles and the data rows of the file, as lists of texts."""
        self.ensure_one()
        if not self.file:
            raise UserError(self.env._("Select a file to import."))
        extension = os.path.splitext(self.file_name or "")[1].lower()
        reader = self.env["base_import.import"].new({
            "file": BinaryBytes(self.file.content, self.file_name),
            "file_name": self.file_name,
            "file_type": "text/csv" if extension in (".csv", ".txt") else False,
        })
        options = {
            "quoting": '"',
            "separator": "" if self.separator == "auto" else self.separator,
            "encoding": "",
        }
        try:
            _length, rows = reader._read_file(options)
        except UserError:
            raise
        except Exception as error:
            raise UserError(self.env._("The file cannot be read: %s", error)) from error
        # The standard reader writes the line breaks of XLS files as HTML.
        rows = [[str(value).replace("<br/>", "\n").strip() for value in row] for row in rows]
        titles = rows.pop(0) if self.has_header and rows else []
        if not rows:
            raise UserError(self.env._("There are no rows to import in this file."))
        return titles, rows

    def action_read_columns(self):
        self.ensure_one()
        self.order_id._check_can_import_lines()
        titles, rows = self._read_file()
        width = max(len(row) for row in [titles, *rows])
        titles += [""] * (width - len(titles))
        columns = [
            {
                "position": index + 1,
                "header": title,
                "sample": next((row[index] for row in rows if len(row) > index and row[index]), ""),
                "target": target,
            }
            for index, (title, target) in enumerate(
                zip(titles, self._guess_targets(titles), strict=True)
            )
        ]
        self.row_ids.unlink()
        self.column_ids.unlink()
        self.write({
            "state": "columns",
            "column_ids": [Command.create(column) for column in columns],
        })
        return self._reopen()

    def _guess_targets(self, titles):
        """Return what each column holds: from the saved columns, or else from the titles."""
        keys = [title.casefold() for title in titles]
        targets = [False] * len(keys)
        mapping = self.env["sale.order.line.import.mapping"]._find_for_order(self.order_id)
        if mapping and mapping.has_header == self.has_header:
            if self.has_header:
                saved = {
                    (column.header or "").strip().casefold(): column.target
                    for column in mapping.column_ids
                }
                targets = [saved.get(key, False) if key else False for key in keys]
            else:
                saved = {column.position: column.target for column in mapping.column_ids}
                targets = [saved.get(index + 1, False) for index in range(len(keys))]
            if "quantity" in targets and set(targets) & set(PRODUCT_TARGETS):
                return self._keep_first(targets)
            # Not the usual file of this customer: it may be the template.

        known = {title: target for target, names in COLUMN_TITLES.items() for title in names}
        for target, label in [*IMPORT_TARGETS, *self._get_target_labels().items()]:
            known[label.casefold()] = target
        targets = [
            target or known.get(key, False) for target, key in zip(targets, keys, strict=True)
        ]
        if not self._is_discount_enabled():
            targets = [target if target != "discount" else False for target in targets]
        return self._keep_first(targets)

    @api.model
    def _keep_first(self, targets):
        """Clear the targets found a second time: a target is read from one column."""
        return [
            target if target not in targets[:index] else False
            for index, target in enumerate(targets)
        ]

    @api.model
    def _get_target_labels(self):
        """Return {target: label in the language of the user}."""
        field = self.env["sale.order.line.import.column"]._fields["target"]
        return dict(field._description_selection(self.env))

    @api.model
    def _is_discount_enabled(self):
        return self.env["product.pricelist.item"]._is_discount_feature_enabled()

    # === STEP 2: COLUMNS === #

    def _get_positions(self):
        """Return {target: index of its column}, after checking the choices of the user."""
        self.ensure_one()
        labels = self._get_target_labels()
        positions = {}
        for column in self.column_ids.filtered("target"):
            if column.target in positions:
                raise UserError(
                    self.env._("%s is selected for more than one column.", labels[column.target])
                )
            positions[column.target] = column.position - 1
        if not positions.keys() & set(PRODUCT_TARGETS):
            raise UserError(
                self.env._(
                    "Select the column of the product: %s.",
                    ", ".join(labels[target] for target in PRODUCT_TARGETS),
                )
            )
        if "quantity" not in positions:
            raise UserError(self.env._("Select the column of the quantity."))
        if "discount" in positions and not self._is_discount_enabled():
            raise UserError(
                self.env._("Enable Discounts in the Sales settings to import a discount.")
            )
        return positions

    def _save_mapping(self):
        Mapping = self.env["sale.order.line.import.mapping"]
        company = self.order_id.company_id
        partner = self.env["res.partner"]
        if self.remember == "partner":
            partner = self.order_id.partner_id.commercial_partner_id
        mapping = Mapping._find(company, partner) or Mapping.create({
            "company_id": company.id,
            "partner_id": partner.id,
        })
        mapping.write({
            "has_header": self.has_header,
            "column_ids": [
                Command.clear(),
                *(
                    Command.create({
                        "position": column.position,
                        "header": column.header,
                        "target": column.target,
                    })
                    for column in self.column_ids.filtered("target")
                ),
            ],
        })

    def action_preview(self):
        self.ensure_one()
        self.order_id._check_can_import_lines()
        positions = self._get_positions()
        _titles, file_rows = self._read_file()
        rows = [
            {
                target: row[index] if index < len(row) else ""
                for target, index in positions.items()
            }
            for row in file_rows
        ]
        products = self._find_products(rows)
        uoms = defaultdict(self.env["uom.uom"].browse)
        for uom in self.env["uom.uom"].search([]):
            uoms[uom.name.casefold()] |= uom
        line_types = self._get_line_types()
        values = [
            {"row_number": number, **self._prepare_row(row, products, uoms, line_types)}
            for number, row in enumerate(rows, start=2 if self.has_header else 1)
            if any(row.values())
        ]
        if not values:
            raise UserError(self.env._("The selected columns are empty."))
        if self.remember:
            self._save_mapping()
        self.row_ids.unlink()
        self.write({"state": "preview", "row_ids": [Command.create(vals) for vals in values]})
        return self._reopen()

    @api.model
    def _get_line_types(self):
        """Return {text of the file: type of line}, in English and in the user language."""
        field = self.env["sale.order.line"]._fields["display_type"]
        types = {
            "product": "product",
            self._get_target_labels()["product_name"].casefold(): "product",
        }
        for line_type, label in [*field.selection, *field._description_selection(self.env)]:
            types[label.casefold()] = line_type
        return types

    def _find_products(self, rows):
        """Search the products of the whole file at once.

        :return: {(target, text): products}; several products mean that the text is ambiguous
        """
        Product = self.env["product.product"]
        base_domain = Domain("sale_ok", "=", True) & Domain(
            Product._check_company_domain(self.order_id.company_id)
        )
        texts = defaultdict(set)
        for row in rows:
            if target := self._get_product_target(row):
                texts[target].add(row[target])
        found = defaultdict(Product.browse)

        for field in ("default_code", "barcode"):
            if texts[field]:
                domain = base_domain & Domain(field, "in", list(texts[field]))
                for product in Product.search(domain):
                    found[field, product[field]] |= product

        # A name can be "Desk", "[FURN_01] Desk (White)" as shown by Odoo, or just a code.
        names = texts["product_name"]
        if names:
            codes = {name: self._get_code_of_name(name) for name in names}
            by_code = defaultdict(Product.browse)
            domain = base_domain & Domain("default_code", "in", list(codes.values()))
            for product in Product.search(domain):
                by_code[product.default_code] |= product

            searched = {part for name in names for part in (name, name.rsplit(" (", 1)[0])}
            by_name = defaultdict(Product.browse)
            by_display_name = defaultdict(Product.browse)
            domain = base_domain & Domain.OR(
                Domain("name", "=ilike", escape_like_value(name)) for name in searched
            )
            for product in Product.search(domain):
                by_name[product.name.casefold()] |= product
                by_display_name[product.display_name.casefold()] |= product

            for name in names:
                key, code = name.casefold(), codes[name]
                matches = [by_display_name[key], by_name[key], by_code[code]]
                if code != name:
                    matches.reverse()  # "[CODE] Name": the code says more than the name
                found["product_name", name] = next(filter(None, matches), Product)
        return found

    @api.model
    def _get_code_of_name(self, name):
        """Return "CODE" for "[CODE] Name", or the text itself."""
        match = re.match(r"\[([^\]]+)\]", name)
        return match[1].strip() if match else name

    @api.model
    def _get_product_target(self, row):
        """Return the column that identifies the product of the row: the first one filled."""
        return next((target for target in PRODUCT_TARGETS if row.get(target)), None)

    def _prepare_row(self, row, products, uoms, line_types):
        """Convert a row of the file to the values of a preview row."""
        target = self._get_product_target(row)
        values = {
            "line_type": "product",
            "product_text": row[target] if target else "",
            "description": row.get("description"),
        }
        errors = []
        type_text = row.get("line_type", "")
        if type_text:
            line_type = line_types.get(type_text.casefold())
            if line_type:
                values["line_type"] = line_type
            else:
                errors.append(self.env._("Unknown line type: %s", type_text))
        if values["line_type"] != "product":
            if not values["description"]:
                errors.append(self.env._("The description is missing"))
            return {**values, "error": "\n".join(errors)}

        product = products[target, row[target]] if target else self.env["product.product"]
        if not target:
            # Odoo accepts a line without product, but in a file it is more often a total or a
            # mistake: take it only if the file says that this row is a line.
            if not type_text or not values["description"] or self._is_product_mandatory():
                errors.append(self.env._("The product is missing"))
        elif not product:
            errors.append(self.env._("Product not found: %s", row[target]))
        elif len(product) > 1:
            names = ", ".join(product.mapped("display_name"))
            errors.append(self.env._("Several products match: %s", names))
            product = product.browse()
        elif product.type == "combo":
            errors.append(self.env._("Combo products must be added by hand"))
        values["product_id"] = product.id

        for name in ("quantity", "price_unit", "discount"):
            text = row.get(name, "")
            if not text:
                if name == "quantity":
                    errors.append(self.env._("The quantity is missing"))
                continue
            try:
                values[name] = parse_number(text)
            except ValueError:
                errors.append(
                    self.env._("Not a number, or it can be read in two ways: %s", text)
                )
            else:
                values[f"has_{name}"] = True
        if values.get("discount", 0) > 100:
            errors.append(self.env._("The discount is over 100%"))

        uom = product.uom_id
        if uom_text := row.get("uom"):
            named = uoms[uom_text.casefold()]
            uom = (named & product.uom_id) or named[:1]
            if not uom or (product and not uom._has_common_reference(product.uom_id)):
                errors.append(self.env._("Invalid unit of measure: %s", uom_text))
                uom = uom.browse()
        values["uom_id"] = uom.id
        return {**values, "error": "\n".join(errors)}

    @api.model
    def _is_product_mandatory(self):
        return self.env["ir.config_parameter"].sudo().get_bool("sale.mandatory_product")

    def action_back(self):
        self.ensure_one()
        self.row_ids.unlink()
        self.state = "file" if self.state == "columns" else "columns"
        return self._reopen()

    # === STEP 3: PREVIEW === #

    def action_import(self):
        self.ensure_one()
        self.order_id._check_can_import_lines()
        if self.error_count and not self.skip_errors:
            raise UserError(
                self.env._("Some rows have errors. Correct the file, or choose to skip them.")
            )
        rows = self.row_ids.filtered(lambda row: not row.error)
        if not rows:
            raise UserError(self.env._("There are no valid rows to import."))
        # Continue the sequence, so that the new lines come after the existing ones.
        sequence = max(self.order_id.order_line.mapped("sequence"), default=0)
        self.order_id.write({
            "order_line": [
                Command.create({**row._prepare_order_line(), "sequence": sequence + index})
                for index, row in enumerate(rows, start=1)
            ]
        })
        return {"type": "ir.actions.act_window_close"}


class SaleOrderLineImportColumn(models.TransientModel):
    _name = "sale.order.line.import.column"
    _description = "Import Order Lines: Column"
    _order = "position, id"

    import_id = fields.Many2one("sale.order.line.import", required=True, ondelete="cascade")
    position = fields.Integer(string="Column", readonly=True)
    header = fields.Char(string="Title", readonly=True)
    sample = fields.Char(string="First Value", readonly=True)
    target = fields.Selection(IMPORT_TARGETS, string="Import As")


class SaleOrderLineImportRow(models.TransientModel):
    _name = "sale.order.line.import.row"
    _description = "Import Order Lines: Row"
    _order = "row_number, id"

    import_id = fields.Many2one("sale.order.line.import", required=True, ondelete="cascade")
    row_number = fields.Integer(string="Row")
    line_type = fields.Selection(
        [
            ("product", "Product"),
            ("line_section", "Section"),
            ("line_subsection", "Subsection"),
            ("line_note", "Note"),
        ],
        required=True,
        default="product",
    )
    product_text = fields.Char(string="In the File")
    product_id = fields.Many2one("product.product")
    description = fields.Text()
    quantity = fields.Float(digits="Product Unit")
    has_quantity = fields.Boolean()
    uom_id = fields.Many2one("uom.uom", string="Unit")
    price_unit = fields.Float(string="Unit Price", digits="Product Price")
    has_price_unit = fields.Boolean()
    discount = fields.Float(string="Discount (%)", digits="Discount")
    has_discount = fields.Boolean()
    error = fields.Text()

    def _prepare_order_line(self):
        self.ensure_one()
        if self.line_type != "product":
            return {"display_type": self.line_type, "name": self.description}
        values = {"product_id": self.product_id.id, "product_uom_qty": self.quantity}
        if self.uom_id:
            values["product_uom_id"] = self.uom_id.id
        if self.description:
            values["name"] = self.description
        # Without a value in the file, Odoo computes the price and the discount as usual.
        if self.has_price_unit:
            values["price_unit"] = self.price_unit
        if self.has_discount:
            values["discount"] = self.discount
        return values
