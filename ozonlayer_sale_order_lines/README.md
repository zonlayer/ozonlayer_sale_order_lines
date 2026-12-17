# Sale Lines Import Export

By [Ozon Layer](https://ozonlayer.com), for Odoo 20.

## Configuration

1. In **Sales > Configuration > Settings > Quotations & Orders**, turn on
   **Import & Export Order Lines** for the company.
2. In **Settings > Users**, under **Sales**, set **Import & Export Order Lines** to *Allowed* for the
   users concerned. Sales administrators have it.

The buttons are shown only if the setting is on and the user has the access right.

## Import

On a quotation, click **Import Lines**. For a first import, click **Download Template**: an XLSX file
with example lines to replace, and a sheet that explains each column. The examples use your own
products when there are some.


1. **File**: XLSX, XLS, ODS, CSV or TXT. Only the first sheet is read.
2. **Columns**: check what each column holds. Usual titles are recognized. A product (internal
   reference, barcode or name) and a quantity are required. The choices can be remembered for the
   customer or for all customers; see **Sales > Configuration > Order Lines Import Columns**.
3. **Preview**: rows with errors are in red. Correct the file, or skip them.

The lines are added after the existing ones. Without a price in the file, the pricelist applies.

`1,234` is refused because it can mean 1.234 or 1234: write `1.234` or `1234`.
Combo products must be added by hand.

## Export

**Export Lines** downloads the lines of an order in any state, as XLSX. The file can be imported in
another quotation, sections and notes included. Down payments are left out.
