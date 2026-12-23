# Pack `vat_invoice_eu`

Supplier invoices from Italy, Germany, France, Spain, Switzerland and Belgium.

A pack holds everything that is specific to one use case; the engine in
`src/engine/` stays the same for every pack.

Today this pack holds only the table of allowed VAT rates per country
(`reference/allowed-vat-rates.csv`). The extraction schema, the prompt and the
checks still live in the engine and will move here with the pack loader.
