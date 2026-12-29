# This file is part papyrus module for Tryton.
# The COPYRIGHT file at the top level of this repository contains
# the full copyright notices and license terms.
import json
from datetime import date, timedelta
from decimal import Decimal
from stdnum import ean
from trytond.pool import PoolMeta, Pool
from trytond.model import fields, ModelSQL, ModelView, sequence_ordered
from trytond.wizard import Wizard, StateAction
from trytond.pyson import PYSONEncoder, Eval, Bool, If
from trytond.exceptions import UserError, UserWarning
from trytond.i18n import gettext
from trytond.transaction import Transaction
from trytond.modules.product import price_digits
from . import tools


class Queue(metaclass=PoolMeta):
    __name__ = 'papyrus.queue'

    @classmethod
    def _get_model_type(cls):
        return super()._get_model_type() + [
            ('invoice', 'Supplier Invoice'),
            ]


class Party(metaclass=PoolMeta):
    __name__ = 'party.party'

    papyrus_group_lines_by_tax = fields.Boolean('Papyrus Group Lines by Tax')


class Document(metaclass=PoolMeta):
    __name__ = 'papyrus.document'
    invoice = fields.One2Many('account.invoice', 'document', "Account Invoice",
        size=1, add_remove=[('document', '=', None)],
        domain=[('type', '=', 'in')],
        context={
            'papyrus_invoice_type': 'in',
            'company': Eval('document_company', -1),
        }, states={
            'invisible': (Eval('model_type') != 'invoice'),
        }, depends=['document_company', 'model_type'])

    @classmethod
    def __setup__(cls):
        super().__setup__()
        cls._check_company.add('invoice')
        cls._check_model_exists.add('invoice')

    def get_party(self, name):
        if self.model_type == 'invoice' and self.invoice:
            Party = Pool().get('party.party')
            party = self.invoice[0].party
            if Party.search([('id', '=', party.id)], limit=1):
                return party.id
        return super().get_party(name)

    @classmethod
    def _search_party(cls, clause):
        return super()._search_party(clause) + [
            ('invoice.party',) + tuple(clause[1:]),
            ]

    def guess_model_types(self):
        types = super().guess_model_types()
        types.update({
                'invoice': 'Supplier invoice',
                })
        return types

    def guess_invoice_messages(self):
        info = self.get_company_info()
        system = {
            "role": "system",
            "content": (
                "You are an expert at extracting structured data from invoice "
                "documents where the seller is the supplier and the buyer is "
                f"{info}. Return ONLY JSON (no markdown) valid per the "
                "provided schema. Use numbers for monetary/quantitative "
                "fields; use null when unknown. Extract seller/buyer info "
                "(names, VAT/tax ID), document number, dates, "
                "and preserve invoice_number exactly as printed, including "
                "all internal spaces. Never remove spaces or replace them "
                "with hyphens or other characters. Extract "
                "currency, our order number, supplier order number, supplier "
                "delivery note number, line items (codes, EANs, descriptions, "
                "quantities, unit prices, taxes), and totals. Return line_items "
                "in their visual order in the PDF, page by page and top to bottom. "
                "Do not reorder or group lines by product, tax, code or amount. "
                "If a line contains both "
                "our/internal product code and the supplier's product code, "
                "keep them separate: product_code is our/internal code and "
                "party_product_code is the supplier code. Return in "
                "unit_price the price of exactly one billed unit. If the "
                "document has a separate price-base column, often labeled "
                "Unidad Precio or shown as values like (100), (10), (1), box, "
                "pack, etc., copy that value into unit and use it to "
                "normalize unit_price to one unit. Never invent or guess a "
                "quantity base that is not clearly written in the document. "
                "Extract cost_price only when the document explicitly shows "
                "a cost or cost base distinct from the unit price; otherwise "
                "return null. "
                "quantity must be the real number of billed units, and line "
                "totals must stay as the full line totals from the document. "
                "When the document shows withholdings such as IRPF, treat "
                "them as tax/withholding adjustments instead of product or "
                "service line items. Do not create a separate line item only "
                "for the withholding; reflect it through taxes, totals, or "
                "notes when needed."
            )
        }
        user = {
            "role": "user",
            "content": [{
                    "type": "text",
                    "text": (
                        "Parse this business document and output STRICT JSON "
                        "matching the schema. No extra text."
                        ),
                    }],
            }
        if self.data is not None:
            user["content"].append({
                    "type": "file",
                    "file": {
                        "filename": self.filename,
                        "file_data": tools.to_url_data(self.data),
                        }
                    })
        return [system, user]

    def guess_invoice_schema(self):
        return {
            'name': 'invoice',
            'strict': True,
            'schema': {
                'type': 'object',
                'properties': {
                    'invoice_number': {
                        'type': 'string',
                        },
                    'issue_date': {
                        'type': 'string',
                        'description': 'ISO 8601 date (YYYY-MM-DD) if possible.',
                        },
                    'due_date': {
                        'type': 'string',
                        'description': 'ISO 8601 date (YYYY-MM-DD) if present.',
                        },
                    'currency': {
                        'type': 'string',
                        'description': 'ISO 4217 currency code, e.g., EUR, USD.',
                        },
                    'our_order_number': {
                        'type': ['string', 'null'],
                        },
                    'party_order_number': {
                        'type': ['string', 'null'],
                        },
                    'party_shipment_number': {
                        'type': ['string', 'null'],
                        },
                    'seller': {
                        'type': 'object',
                        'properties': {
                            'name': {'type': 'string'},
                            'vat': {'type': ['string', 'null']},
                        },
                        'required': ['name', 'vat'],
                        'additionalProperties': False
                    },
                    'buyer': {
                        'type': 'object',
                        'properties': {
                            'name': {'type': 'string'},
                            'vat': {'type': ['string', 'null']},
                        },
                        'required': ['name', 'vat'],
                        'additionalProperties': False
                    },
                    'line_items': {
                        'type': 'array',
                        'items': {
                            'type': 'object',
                            'properties': {
                                'product_code': {'type': ['string', 'null']},
                                'party_product_code': {
                                    'type': ['string', 'null']},
                                'ean': {'type': ['string', 'null']},
                                'description': {'type': 'string'},
                                'quantity': {'type': 'number'},
                                'unit': {
                                    'type': 'string',
                                    'description': ('Unit of measure or the '
                                        'explicit price-base shown in the '
                                        'document, such as (100), (10), (1), '
                                        'box or pack.'),
                                    },
                                'unit_price': {
                                    'type': 'number',
                                    'description': ('Net unit price for one '
                                        'billed unit. If the document shows '
                                        'the price for an explicit base '
                                        'quantity such as (100), (10), (1), '
                                        'per box or per pack, normalize it to '
                                        'one unit and keep that explicit base '
                                        'in unit.'),
                                    },
                                'discount': {
                                    'type': 'number',
                                    'description': ('Discount rate as a percentage, e.g., 10 for 10%. '
                                    'If the document shows a discount amount, calculate the discount rate '
                                    'as (discount_amount / (quantity * unit_price)) * 100.'),
                                    },
                                'line_total_excl_tax': {
                                    'type': 'number'},
                                'cost_price': {
                                    'type': ['number', 'null'],
                                    'description': ('Explicit unit cost or '
                                        'cost base shown on the document, if '
                                        'different from the unit price.'),
                                    },
                                'tax_rate': {'type': 'number'},
                            },
                            'required': [
                                'product_code', 'party_product_code', 'ean',
                                 'description', 'quantity',
                                 'unit', 'unit_price', 'discount',
                                 'cost_price', 'line_total_excl_tax',
                                 'tax_rate',
                                 ],
                            'additionalProperties': False
                        }
                    },
                    'totals': {
                        'type': 'object',
                        'properties': {
                            'subtotal': {'type': 'number'},
                            'tax': {'type': 'number'},
                            'total': {'type': 'number'},
                        },
                        'required': ['subtotal', 'tax', 'total'],
                        'additionalProperties': False
                    },
                    'notes': {
                        'type': ['string', 'null'],
                        },
                },
                'required': ['invoice_number', 'issue_date',
                     'due_date', 'currency', 'our_order_number',
                     'party_order_number', 'party_shipment_number', 'seller',
                     'buyer', 'line_items', 'totals', 'notes'],
                'additionalProperties': False
            }
        }

    def guess_invoice(self):
        pool = Pool()
        Invoice = pool.get('account.invoice')
        Currency = pool.get('currency.currency')
        PapyrusInvoiceLine = pool.get('papyrus.invoice.line')

        if self.model_type != 'invoice':
            return

        messages = self.guess_invoice_messages()
        schema = self.guess_invoice_schema()
        data = self.extract_data_with_llm('invoice', messages, schema)
        if not data:
            return

        if self.invoice:
            invoice = self.invoice[0]
        else:
            invoice = Invoice()
            invoice.document = self
            invoice.type = 'in'
            invoice.on_change_type()
            invoice.company = self.document_company
            invoice.on_change_company()

        if (getattr(invoice, 'papyrus_lines', None)
                and not Transaction().context.get('papyrus_reinspect')):
            invoice.papyrus_lines = []
            invoice.save()

        if not getattr(invoice, 'party', None):
            seller = data.get('seller', {})
            invoice.party = self.find_invoice_party_from_data(seller, data)
            if not invoice.party:
                tools.logger.warning(
                    'Document %s extracted invoice data but no '
                    'supplier party was matched; skipping invoice creation '
                    '(seller_name=%s, seller_vat=%s)',
                    self.id, seller.get('name'), seller.get('vat'))
                return
            invoice.on_change_party()

        currency_code = (data.get('currency') or '').upper()
        if currency_code:
            currencies = Currency.search([('code', '=', currency_code)],
                limit=1)
            if currencies:
                invoice.currency, = currencies

        invoice.save()

        if not invoice.reference:
            invoice.reference = data['invoice_number']
        if not invoice.invoice_date:
            invoice.invoice_date = tools.to_date(data['issue_date'])
        if not invoice.papyrus_untaxed_amount:
            invoice.papyrus_untaxed_amount = tools.to_decimal(
                data['totals']['subtotal'])
            if invoice.papyrus_untaxed_amount is not None:
                invoice.papyrus_untaxed_amount = invoice.currency.round(
                    invoice.papyrus_untaxed_amount).quantize(
                        Decimal(1).scaleb(-invoice.currency.digits))
        if not invoice.papyrus_total_amount:
            invoice.papyrus_total_amount = tools.to_decimal(
                data['totals']['total'])
            if invoice.papyrus_total_amount is not None:
                invoice.papyrus_total_amount = invoice.currency.round(
                    invoice.papyrus_total_amount).quantize(
                        Decimal(1).scaleb(-invoice.currency.digits))
        seller = data.get('seller', {})
        seller_name = (seller.get('name') or '').strip().upper()
        if seller_name:
            invoice.papyrus_name = seller_name

        lines = getattr(invoice, 'papyrus_lines', None)

        items = data.get('line_items', [])
        group_by_tax = invoice.party.papyrus_group_lines_by_tax
        groups = {}
        for sequence, item in enumerate(items, 1):
            key = sequence
            if group_by_tax:
                rate = item.get('tax_rate')
                key = str(rate) if rate is not None else ''
            groups.setdefault(key, []).append(sequence)
        quantities = {seqs[0]: [items[i - 1]['quantity'] for i in seqs]
            for seqs in groups.values()}

        if lines:
            PapyrusInvoiceLine.find_product(invoice.party, lines)
        else:
            lines = []
            for sequence, item in enumerate(items, 1):
                line = PapyrusInvoiceLine.build(item, currency=invoice.currency)
                line.sequence = sequence
                lines.append(line)
            PapyrusInvoiceLine.find_product(invoice.party, lines)
            if group_by_tax:
                original_lines = lines
                lines = []
                for tax, sequences in groups.items():
                    tax_lines = [original_lines[i - 1] for i in sequences]
                    if len(tax_lines) == 1:
                        lines.append(tax_lines[0])
                        continue
                    amount = Decimal(0)
                    products = set()
                    for line in tax_lines:
                        line_amount = getattr(line, 'amount', None)
                        if line_amount is None:
                            quantity = getattr(line, 'quantity', None)
                            unit_price = getattr(line, 'unit_price', None)
                            if quantity is not None and unit_price is not None:
                                discount_rate = getattr(
                                    line, 'discount_rate', None)
                                if discount_rate:
                                    unit_price *= (
                                        Decimal('100') - discount_rate
                                        ) / Decimal('100')
                                line_amount = quantity * unit_price
                        if line_amount is not None:
                            amount += line_amount
                        product = getattr(line, 'product', None)
                        if product:
                            products.add(product)
                    line = PapyrusInvoiceLine()
                    line.sequence = tax_lines[0].sequence
                    line.description = 'Taxes %s' % (tax or '0')
                    line.quantity = Decimal(1)
                    line.unit_price = amount
                    line.amount = amount
                    line.taxes = tax or None
                    if len(products) == 1:
                        line.product, = products
                    lines.append(line)
            invoice.papyrus_lines = lines

        def accepted(line):
            product = getattr(line, 'product', None)
            if not product and getattr(line, 'invoice_line', None):
                product = line.invoice_line.product
            return not product or PapyrusInvoiceLine.accept_invoice_product(
                product, quantities.get(getattr(line, 'sequence', None),
                    [getattr(line, 'quantity', None)]))

        eligible = [line for line in lines if accepted(line)]
        if eligible:
            PapyrusInvoiceLine.find_invoice_line(
                invoice.party, eligible, data, invoice=invoice)
        rejected = []
        for line in lines:
            if not getattr(line, 'group', None) and not accepted(line):
                line.product = line.invoice_line = None
                if line.id is not None and line.id >= 0:
                    rejected.append(line)
        if rejected:
            PapyrusInvoiceLine.write(rejected, {
                'product': None})
        invoice.create_invoice_lines_from_papyrus_lines()
        invoice.save()

    def find_invoice_party_from_data(self, data, extracted_data=None):
        Party = Pool().get('party.party')
        role_domain = [('supplier', '=', True)] if 'supplier' in Party._fields else []

        if not data:
            return

        vat = data.get('vat')
        if vat:
            normalized_vat = ''.join(char for char in vat if char.isalnum())
            normalized_vat = normalized_vat.upper()
            for code in (normalized_vat,
                    (not normalized_vat.startswith('ES')
                        and 'ES' + normalized_vat) or None):
                if not code:
                    continue
                parties = Party.search([
                        ('identifiers.code', '=', code),
                        ] + role_domain,
                    limit=1)
                if parties:
                    return parties[0]

        name = (data.get('name') or '').strip().upper()
        if not name:
            return
        issue_date = tools.to_date(
            extracted_data and extracted_data.get('issue_date'))
        cutoff = (issue_date or date.today()) - timedelta(days=730)
        papyrus_party, papyrus_similarity = tools.find_party_by_similarity(
            name, model_name='account.invoice', role_field='supplier',
            related_party_field='party', related_date_field='invoice_date',
            cutoff=cutoff)
        if papyrus_similarity == 1:
            return papyrus_party

        party, party_similarity = tools.find_party_by_similarity(name,
            role_domain)
        if party_similarity == 1:
            return party
        if papyrus_similarity >= party_similarity:
            return papyrus_party
        return party

class Invoice(metaclass=PoolMeta):
    __name__ = 'account.invoice'
    document = fields.Many2One('papyrus.document', "Document")
    papyrus_name = fields.Char('Papyrus Name')
    papyrus_untaxed_amount = fields.Numeric('Papyrus Untaxed Amount',
        digits='currency', states={
            'invisible': ~Bool(Eval('papyrus_untaxed_amount')),
            })
    papyrus_untaxed_amount_matches = fields.Function(fields.Boolean(
            'Papyrus Untaxed Amount Matches', states={
                'invisible': ~Bool(Eval('papyrus_untaxed_amount')),
                }), 'get_papyrus_untaxed_amount_matches')
    papyrus_lines_untaxed_amount = fields.Function(fields.Numeric(
            'Papyrus Lines Untaxed Amount', digits='currency', states={
                'invisible': Bool(Eval('papyrus_untaxed_amount_matches')),
                }), 'get_papyrus_lines_untaxed_amount')
    papyrus_total_amount = fields.Numeric('Papyrus Total Amount',
        digits='currency', states={
            'invisible': ~Bool(Eval('papyrus_total_amount')),
            })
    papyrus_total_amount_matches = fields.Function(fields.Boolean(
            'Papyrus Total Amount Matches', states={
                'invisible': ~Bool(Eval('papyrus_total_amount')),
                }), 'get_papyrus_total_amount_matches')
    papyrus_lines = fields.One2Many('papyrus.invoice.line', 'invoice',
        'Papyrus Lines', states={
            'invisible': ~Bool(Eval('papyrus_lines')),
            })

    def get_papyrus_untaxed_amount_matches(self, name):
        if not isinstance(self.papyrus_untaxed_amount, Decimal):
            return False
        Document = Pool().get('papyrus.document')
        return Document.amounts_match(
            self.papyrus_lines_untaxed_amount, self.papyrus_untaxed_amount)

    def get_papyrus_total_amount_matches(self, name):
        return False

    def get_papyrus_lines_untaxed_amount(self, name):
        return sum([x.amount for x in getattr(self, 'papyrus_lines', [])
                if x.amount])

    @classmethod
    def __setup__(cls):
        super().__setup__()
        cls._check_modify_exclude.add('document')
        cls._buttons.update({
                'create_lines': {
                    'invisible': ~Bool(Eval('papyrus_lines'))
                    | (Eval('state') != 'draft'),
                    'depends': ['papyrus_lines', 'state'],
                    },
                })

    @classmethod
    def default_get(cls, fields_names=None, with_rec_name=True,
            with_default=True):
        defaults = super().default_get(fields_names, with_rec_name, with_default)
        invoice_type = Transaction().context.get('papyrus_invoice_type')
        if (with_default and invoice_type
                and (fields_names is None or 'type' in fields_names)):
            defaults['type'] = invoice_type
        return defaults

    def create_invoice_lines_from_papyrus_lines(self):
        pool = Pool()
        InvoiceLine = pool.get('account.invoice.line')
        PapyrusInvoiceLine = pool.get('papyrus.invoice.line')
        Group = pool.get('papyrus.invoice.line.group')

        to_save = []
        to_update = []
        processed = set()
        papyrus_lines = list(getattr(self, 'papyrus_lines', []))
        next_sequence = max((getattr(line, 'sequence', None) or 0
            for line in papyrus_lines), default=0) + 1
        for papyrus_line in papyrus_lines:
            if getattr(papyrus_line, 'sequence', None) is None:
                papyrus_line.sequence = next_sequence
                next_sequence += 1
                to_save.append(papyrus_line)
            group = getattr(papyrus_line, 'group', None)
            if group and group.invoice_lines:
                if group in processed:
                    continue
                processed.add(group)
                for target in group.invoice_lines:
                    if (group.invoice != self or (target.invoice
                                and target.invoice != self)
                            or (not target.invoice and (
                                    target.company != self.company
                                    or target.party != self.party
                                    or target.currency != self.currency
                                    or target.invoice_type != self.type))):
                        raise UserError(gettext(
                                'papyrus_model.msg_invalid_assignment'))
                    if not target.invoice:
                        target.invoice = self
                        to_update.append(target)
                continue
            invoice_line = getattr(papyrus_line, 'invoice_line', None)
            if not invoice_line:
                invoice_line = papyrus_line.get_invoice_line()
            if not invoice_line:
                continue
            group, = Group.create([{'invoice': self.id}])
            papyrus_line.group = group
            invoice_line.papyrus_group = group
            invoice_line.invoice = self
            to_update.append(invoice_line)
            if papyrus_line not in to_save:
                to_save.append(papyrus_line)

        if to_save:
            PapyrusInvoiceLine.save(to_save)
        if to_update:
            InvoiceLine.save(to_update)
        if to_save or to_update:
            self.on_change_lines()

    @classmethod
    @ModelView.button
    def create_lines(cls, invoices):
        for invoice in invoices:
            if not invoice.document or invoice.state != 'draft':
                continue

            invoice.lock()
            invoice.create_invoice_lines_from_papyrus_lines()
            invoice.save()

    @classmethod
    def post(cls, invoices):
        Warning = Pool().get('res.user.warning')
        for invoice in invoices:
            attached = {group for group in {
                    line.group for line in invoice.papyrus_lines if line.group}
                if group.invoice_lines and all(
                    target.invoice == invoice for target in group.invoice_lines)}
            pending = [line for line in invoice.papyrus_lines
                if line.group not in attached]
            if pending:
                key = 'papyrus_pending_invoice_lines.%s' % invoice.id
                if Warning.check(key):
                    raise UserWarning(key, gettext(
                            'papyrus_model.msg_papyrus_pending_lines',
                            document=invoice.rec_name, total=len(pending)))
        super().post(invoices)

    @classmethod
    def copy(cls, invoices, default=None):
        if default is None:
            default = {}
        else:
            default = default.copy()
        for field in ('document', 'papyrus_lines', 'papyrus_name',
                'papyrus_untaxed_amount', 'papyrus_total_amount'):
            default.setdefault(field, None)
        return super().copy(invoices, default=default)

    @classmethod
    def create(cls, vlist):
        invoices = super().create(vlist)
        for invoice in invoices:
            if invoice.type != 'in' or not invoice.document:
                continue
            if not invoice.document.extracted_data:
                continue
            try:
                data = json.loads(invoice.document.extracted_data)
            except (TypeError, ValueError):
                continue
            seller = data.get('seller') or {}
            name = (seller.get('name') or '').strip().upper()
            if not name:
                continue
            if invoice.papyrus_name == name:
                continue
            invoice.papyrus_name = name
            invoice.save()
        return invoices

    @classmethod
    def write(cls, *args):
        super().write(*args)
        actions = iter(args)
        for invoices, values in zip(actions, actions):
            if 'party' not in values:
                continue
            for invoice in invoices:
                if invoice.type != 'in' or not invoice.document:
                    continue
                if not invoice.document.extracted_data:
                    continue
                try:
                    data = json.loads(invoice.document.extracted_data)
                except (TypeError, ValueError):
                    continue
                seller = data.get('seller') or {}
                name = (seller.get('name') or '').strip().upper()
                if not name:
                    continue
                if invoice.papyrus_name == name:
                    continue
                super().write([invoice], {'papyrus_name': name})

class PapyrusInvoiceLine(sequence_ordered(), ModelSQL, ModelView):
    __name__ = 'papyrus.invoice.line'

    _match_invoice_line_party = True

    invoice = fields.Many2One('account.invoice', 'Invoice', required=True,
        ondelete='CASCADE')
    currency = fields.Function(fields.Many2One('currency.currency', 'Currency'),
        'on_change_with_currency')
    product_code = fields.Char('Product Code')
    external_code = fields.Char('External Code')
    ean = fields.Char('EAN')
    description = fields.Text('Description')
    quantity = fields.Float('Quantity')
    unit_price = fields.Numeric('Unit Price', digits=price_digits)
    cost_price = fields.Numeric('Cost Price', digits=price_digits)
    discount_rate = fields.Numeric('Discount (%)', digits=(16, 4))
    taxes = fields.Char('Taxes')
    amount = fields.Numeric('Amount', digits='currency')
    amount_matches = fields.Function(fields.Boolean('Amount Matches'),
            'get_amount_matches')
    product = fields.Many2One('product.product', 'Product')
    group = fields.Many2One('papyrus.invoice.line.group', 'Assignment',
        ondelete='SET NULL', readonly=True,
        domain=[('invoice', '=', Eval('invoice', -1))])
    # Keep the individual match for integrations that handle 1:1 lines.
    invoice_line = fields.Function(fields.Many2One('account.invoice.line',
            'Invoice Line'), 'get_single_invoice_line')
    invoice_line_issue = fields.Function(fields.Char('Invoice Line Issue'),
            'get_invoice_line_issue')

    @fields.depends('invoice', '_parent_invoice.currency')
    def on_change_with_currency(self, name=None):
        return self.invoice.currency if self.invoice else None

    @classmethod
    def __register__(cls, module_name):
        table = cls.__table_handler__(module_name)
        if (table.column_exist('quantity')
                and table.column_is_type('quantity', 'numeric')):
            table.alter_type('quantity', cls.quantity.sql_type().base)
        super().__register__(module_name)

    @classmethod
    def __setup__(cls):
        super().__setup__()
        cls._buttons['assign_lines'] = {
            'invisible': Eval('_parent_invoice', {}).get('state') != 'draft',
            'depends': ['invoice'],
            }
        cls._buttons['unassign'] = {
            'invisible': ~Bool(Eval('group'))
            | (Eval('_parent_invoice', {}).get('state') != 'draft'),
            'depends': ['group', 'invoice'],
            }

    @classmethod
    @ModelView.button_action('papyrus_model.act_assign_selected_lines')
    def assign_lines(cls, lines):
        pass

    @classmethod
    @ModelView.button
    def unassign(cls, lines):
        pool = Pool()
        Invoice = pool.get('account.invoice')
        Group = pool.get('papyrus.invoice.line.group')
        invoices = {line.invoice for line in lines}
        Invoice.lock(list(invoices))
        if any(i.state != 'draft' or not i.document for i in invoices):
            raise UserError(gettext('papyrus_model.msg_invalid_assignment'))
        groups = {line.group for line in lines if line.group}
        if groups:
            Group.delete(list(groups))

    def get_single_invoice_line(self, name):
        if (self.group and len(self.group.papyrus_lines) == 1
                and len(self.group.invoice_lines) == 1):
            return self.group.invoice_lines[0].id

    @classmethod
    def delete(cls, lines):
        Group = Pool().get('papyrus.invoice.line.group')
        groups = {line.group for line in lines if line.group}
        super().delete(lines)
        empty = [group for group in groups if not group.papyrus_lines]
        if empty:
            Group.delete(empty)

    @classmethod
    def build(cls, data, currency=None):
        line = cls()
        product_code = data.get('product_code')
        if isinstance(product_code, str):
            product_code = product_code.replace('\x00', '').strip() or None
        external_code = data.get('party_product_code')
        if isinstance(external_code, str):
            external_code = external_code.replace('\x00', '').strip() or None
        ean_code = data.get('ean')
        if isinstance(ean_code, str):
            ean_code = ean_code.replace('\x00', '').strip() or None
        description = data.get('description')
        if isinstance(description, str):
            description = description.replace('\x00', '').strip()
        line.product_code = product_code
        line.external_code = external_code
        line.ean = ean_code
        line.description = description
        line.quantity = float(data.get('quantity'))
        line.unit_price = tools.to_decimal(data.get('unit_price'))
        line.cost_price = tools.to_decimal(data.get('cost_price'))
        for name in ('unit_price', 'cost_price'):
            value = getattr(line, name)
            if value is not None:
                setattr(line, name, value.quantize(
                    Decimal(1).scaleb(-getattr(cls, name).digits[1])))
        line.discount_rate = tools.to_decimal(data.get('discount'))
        line.amount = tools.to_decimal(data.get('line_total_excl_tax'))
        if line.amount is not None and currency:
            line.amount = currency.round(line.amount).quantize(
                Decimal(1).scaleb(-currency.digits))
        if line.discount_rate is not None:
            line.discount_rate = abs(line.discount_rate).quantize(
                Decimal(1).scaleb(-cls.discount_rate.digits[1]))
        taxes = data.get('tax_rate')
        if taxes is not None:
            line.taxes = str(taxes)
        return line

    def get_amount_matches(self, name):
        Document = Pool().get('papyrus.document')
        quantity = tools.to_decimal(getattr(self, 'quantity', None))
        unit_price = getattr(self, 'unit_price', None)
        amount = getattr(self, 'amount', None)
        if (not isinstance(quantity, Decimal)
                or not isinstance(unit_price, Decimal)
                or not isinstance(amount, Decimal)):
            return False
        discount_rate = getattr(self, 'discount_rate', None)
        if discount_rate:
            unit_price *= (Decimal('100') - discount_rate) / Decimal('100')
        return Document.amounts_match(amount, quantity * unit_price)

    def get_invoice_line(self):
        InvoiceLine = Pool().get('account.invoice.line')

        invoice = self.invoice
        product = getattr(self, 'product', None)
        unit_price = getattr(self, 'unit_price', None)
        if not product or unit_price is None:
            return
        digits = InvoiceLine.unit_price.digits[1]
        exp = Decimal(str(10.0 ** -digits))
        invoice_line = InvoiceLine(type='line')
        invoice_line.invoice = invoice
        invoice_line.sequence = getattr(self, 'sequence', None)
        invoice_line.product = product
        invoice_line.on_change_product()
        invoice_line.description = getattr(self, 'description', None)
        invoice_line.quantity = getattr(self, 'quantity', None)
        discount_rate = getattr(self, 'discount_rate', None)
        if discount_rate:
            unit_price *= (Decimal('100') - discount_rate) / Decimal('100')
        invoice_line.unit_price = unit_price.quantize(exp)
        return invoice_line

    def get_invoice_line_issue(self, name):
        Document = Pool().get('papyrus.document')
        if self.group and self.group.invoice_lines:
            if not self.group.amount_matches:
                return gettext('papyrus_model.msg_assignment_amount',
                    papyrus=self.group.papyrus_amount,
                    invoice=self.group.invoice_amount)
            if len(self.group.papyrus_lines) != 1 or len(
                    self.group.invoice_lines) != 1:
                return
        invoice_line = getattr(self, 'invoice_line', None)
        if not invoice_line:
            if getattr(self, 'product', None):
                return gettext('papyrus_model.msg_invoice_line_not_found',
                    line=self.rec_name, invoice=self.invoice.rec_name)
            return gettext('papyrus_model.msg_invoice_line_missing_product',
                line=self.rec_name, invoice=self.invoice.rec_name)
        issues = []
        product = getattr(self, 'product', None)
        if product is not None and invoice_line.product != product:
            issues.append(gettext('papyrus_model.msg_mismatch_product',
                    papyrus=product.rec_name,
                    invoice=(invoice_line.product.rec_name
                        if invoice_line.product else '')))
        quantity = getattr(self, 'quantity', None)
        if quantity is not None and invoice_line.quantity != quantity:
            issues.append(gettext('papyrus_model.msg_mismatch_quantity',
                    papyrus=quantity,
                    invoice=invoice_line.quantity))
        unit_price = getattr(self, 'unit_price', None)
        discount_rate = getattr(self, 'discount_rate', None)
        if unit_price is not None and discount_rate:
            unit_price *= (Decimal('100') - discount_rate) / Decimal('100')
        if (unit_price is not None
                and not Document.amounts_match(invoice_line.unit_price,
                    unit_price)):
            issues.append(gettext('papyrus_model.msg_mismatch_unit_price',
                    papyrus=unit_price,
                    invoice=invoice_line.unit_price))
        return ', '.join(issues)

    def get_line_candidates(self, candidates):
        Document = Pool().get('papyrus.document')

        def normalize(value):
            if not value:
                return ''
            return ''.join(char for char in value.upper() if char.isalnum())

        def external_codes_for_invoice_line(invoice_line):
            codes = set()
            origin = getattr(invoice_line, 'origin', None)
            product_supplier = getattr(
                origin, 'product_supplier', None) if origin else None
            if product_supplier and product_supplier.code:
                codes.add(product_supplier.code)
            for move in getattr(invoice_line, 'stock_moves', []):
                origin = getattr(move, 'origin', None)
                product_supplier = getattr(origin, 'product_supplier', None)
                if product_supplier and product_supplier.code:
                    codes.add(product_supplier.code)
            return {normalize(code) for code in codes if code}

        product = getattr(self, 'product', None)
        external_code = normalize(getattr(self, 'external_code', None))
        line_candidates = []
        for invoice_line in candidates:
            if product and invoice_line.product == product:
                line_candidates.append(invoice_line)
                continue
            if (external_code
                    and external_code in external_codes_for_invoice_line(
                        invoice_line)):
                line_candidates.append(invoice_line)
        unit_price = getattr(self, 'unit_price', None)
        discount_rate = getattr(self, 'discount_rate', None)
        if unit_price is not None and discount_rate:
            unit_price *= (Decimal('100') - discount_rate) / Decimal('100')
        if unit_price is not None:
            matching = [invoice_line for invoice_line in line_candidates
                if Document.amounts_match(invoice_line.unit_price, unit_price)]
            if matching:
                line_candidates = matching
        return line_candidates

    @classmethod
    def view_attributes(cls):
        return super().view_attributes() + [
            ('/tree/field[@name="amount"]',
                'visual', If(Eval('amount_matches', False), 'success', 'danger')),
            ('/tree/field[@name="group"]',
                'visual', If(Bool(Eval('group')),
                    If(Bool(Eval('invoice_line_issue')),
                        'danger', 'success'), '')),
            ]

    @classmethod
    def get_product_search_fields(cls):
        """Return the extracted fields used to identify a product."""
        return {'product_code', 'external_code', 'description', 'ean'}

    @classmethod
    def get_history_products(cls, party, values_by_field):
        """Map extracted codes and descriptions to historical products."""
        history_by_code = {}
        history_by_description = {}
        history_codes = list(values_by_field.get('product_code', []))
        history_lookup_codes = list(values_by_field.get('external_code', []))
        history_descriptions = list(values_by_field.get('description', []))
        if history_codes or history_lookup_codes or history_descriptions:
            history_domain = [('invoice.party', '=', party),
                ('product', '!=', None)]
            code_values = list(dict.fromkeys(history_codes + history_lookup_codes))
            if code_values and history_descriptions:
                history_domain.append(['OR',
                        ('product_code', 'in', code_values),
                        ('external_code', 'in', code_values),
                        ('description', 'in', history_descriptions),
                        ])
            elif code_values:
                history_domain.append(['OR',
                        ('product_code', 'in', code_values),
                        ('external_code', 'in', code_values),
                        ])
            else:
                history_domain.append(('description', 'in',
                        history_descriptions))
            history_lines = cls.search(history_domain,
                order=[('id', 'DESC')])
            for line in history_lines:
                product = getattr(line, 'product', None)
                if line.product_code and product:
                    history_by_code.setdefault(line.product_code, product)
                if line.external_code and product:
                    history_by_code.setdefault(line.external_code, product)
                if line.description and product:
                    history_by_description.setdefault(line.description,
                        product)

        return history_by_code, history_by_description

    @classmethod
    def find_product(cls, party, lines):
        lines = [line for line in lines if not getattr(line, 'product', None)]
        if not lines:
            return
        pool = Pool()
        Product = pool.get('product.product')
        Identifier = pool.get('product.identifier')
        try:
            ProductSupplier = pool.get('purchase.product_supplier')
        except KeyError:
            ProductSupplier = None

        search_fields = cls.get_product_search_fields()
        values_by_field = {name: set() for name in search_fields}
        for line in lines:
            for name, field_values in values_by_field.items():
                value = getattr(line, name, None)
                if isinstance(value, str):
                    value = value.replace('\x00', '').strip() or None
                    setattr(line, name, value)
                if value:
                    field_values.add(value)
        ean_codes = {ean.compact(code)
            for code in values_by_field.get('ean', ()) if ean.is_valid(code)}
        values = list({value for field_values in values_by_field.values()
            for value in field_values} | ean_codes)

        by_code = {}
        by_name = {}
        by_ean = {}
        if ean_codes:
            identifiers = Identifier.search([
                    ('type', '=', 'ean'),
                    ('code', 'in', list(ean_codes)),
                    ])
            for identifier in identifiers:
                code = ean.compact(identifier.code)
                if code in by_ean:
                    by_ean[code] = None
                else:
                    by_ean[code] = identifier.product
        products_by_code = Product.search([('code', 'in', values)])
        for product in products_by_code:
            if product.code:
                by_code[product.code] = product
        products_by_name = Product.search([('name', 'in', values)])
        for product in products_by_name:
            if product.name:
                by_name[product.name] = product

        if ProductSupplier:
            psuppliers_by_code = ProductSupplier.search([
                    ('party', '=', party),
                    ('code', 'in', values),
                    ])
            for record in psuppliers_by_code:
                product = (record.product or
                    (record.template.products and record.template.products[0]))
                if record.code and product:
                    by_code[record.code] = product
            psuppliers_by_name = ProductSupplier.search([
                    ('party', '=', party),
                    ('name', 'in', values),
                    ])
            for record in psuppliers_by_name:
                product = (record.product or
                    (record.template.products and record.template.products[0]))
                if record.name and product:
                    by_name[record.name] = product
        history_by_code, history_by_description = cls.get_history_products(
            party, values_by_field)

        for line in lines:
            description = (getattr(line, 'description', None)
                if 'description' in search_fields else None)
            product_code = (getattr(line, 'product_code', None)
                if 'product_code' in search_fields else None)
            external_code = (getattr(line, 'external_code', None)
                if 'external_code' in search_fields else None)
            ean_code = (getattr(line, 'ean', None)
                if 'ean' in search_fields else None)
            product = (
                by_ean.get(ean.compact(ean_code))
                if ean_code and ean.is_valid(ean_code) else None)
            if product_code:
                product = product or by_code.get(product_code)
            if not product and external_code:
                product = by_code.get(external_code)
            if not product and description:
                product = by_name.get(description)
            if not product and description:
                product = by_code.get(description)
            if not product and product_code:
                product = by_name.get(product_code)
            if not product and external_code:
                product = by_name.get(external_code)
            if not product and product_code:
                product = history_by_code.get(product_code)
            if not product and external_code:
                product = history_by_code.get(external_code)
            if not product and description:
                product = history_by_description.get(description)
            if product:
                line.product = product
                continue

            if ProductSupplier and product_code:
                records = ProductSupplier.search([
                        ('party', '=', party),
                        ('code', 'ilike', product_code),
                        ], limit=1)
                if records:
                    record, = records
                    if record.product:
                        line.product = record.product
                    elif record.template.products:
                        line.product = record.template.products[0]
                if getattr(line, 'product', None):
                    continue
            if ProductSupplier and external_code:
                records = ProductSupplier.search([
                        ('party', '=', party),
                        ('code', 'ilike', external_code),
                        ], limit=1)
                if records:
                    record, = records
                    if record.product:
                        line.product = record.product
                    elif record.template.products:
                        line.product = record.template.products[0]
                if getattr(line, 'product', None):
                    continue

            if product_code:
                products = Product.search([('code', 'ilike', product_code)],
                    limit=1)
                if products:
                    line.product, = products
                    continue
            if external_code:
                products = Product.search([('code', 'ilike', external_code)],
                    limit=1)
                if products:
                    line.product, = products

        tools.find_product_by_normalized_code(cls, party, lines,
            'purchase.product_supplier', 'invoice.party')

    @classmethod
    def accept_invoice_product(cls, product, quantities):
        """Check a proposed product against the original PDF quantities."""
        return True

    @classmethod
    def find_invoice_line(cls, party, lines, data, invoice=None):
        pool = Pool()
        InvoiceLine = pool.get('account.invoice.line')
        try:
            Purchase = pool.get('purchase.purchase')
        except KeyError:
            Purchase = None

        domain = [('invoice', '=', None), ('papyrus_group', '=', None)]
        if invoice:
            domain.extend([('company', '=', invoice.company.id),
                    ('currency', '=', invoice.currency.id),
                    ('invoice_type', '=', invoice.type)])
            if cls._match_invoice_line_party:
                domain.append(('party', '=', party.id))
        candidate_invoice_lines = InvoiceLine.search(domain)
        candidates = []
        for invoice_line in candidate_invoice_lines:
            if getattr(invoice_line, 'type', None) != 'line':
                continue
            origin = getattr(invoice_line, 'origin', None)
            purchase = getattr(origin, 'purchase', None) if origin else None
            if (getattr(purchase, 'party', None) == party
                    or (purchase and not cls._match_invoice_line_party)):
                candidates.append(invoice_line)
                continue
            for move in getattr(invoice_line, 'stock_moves', []):
                shipment = getattr(move, 'shipment', None)
                if getattr(shipment, 'supplier', None) == party:
                    candidates.append(invoice_line)
                    break

        def normalize(value):
            if not value:
                return ''
            return ''.join(char for char in value.upper() if char.isalnum())

        def purchase_for_invoice_line(invoice_line):
            origin = getattr(invoice_line, 'origin', None)
            purchase = getattr(origin, 'purchase', None) if origin else None
            if purchase:
                return purchase
            for move in getattr(invoice_line, 'stock_moves', []):
                origin = getattr(move, 'origin', None)
                purchase = getattr(origin, 'purchase', None) if origin else None
                if purchase:
                    return purchase

        def shipment_for_invoice_line(invoice_line):
            for move in getattr(invoice_line, 'stock_moves', []):
                shipment = getattr(move, 'shipment', None)
                if shipment:
                    return shipment

        our_order_number = normalize(data.get('our_order_number'))
        party_order_number = normalize(data.get('party_order_number'))
        party_shipment_number = normalize(data.get('party_shipment_number'))
        purchase_matched = False
        our_order_number_value = (data.get('our_order_number') or '').strip()
        party_order_number_value = (
            data.get('party_order_number') or '').strip()
        purchase_domain = []
        if our_order_number_value:
            purchase_domain.extend([
                    ('number', '=', our_order_number_value),
                    ('reference', '=', our_order_number_value),
                    ])
        if party_order_number_value:
            purchase_domain.extend([
                    ('number', '=', party_order_number_value),
                    ('reference', '=', party_order_number_value),
                    ])
        if purchase_domain and Purchase:
            domain = [['OR'] + purchase_domain]
            if cls._match_invoice_line_party:
                domain.append(('party', '=', party))
            purchases = Purchase.search(domain)
            if purchases:
                matching = []
                for invoice_line in candidates:
                    purchase = purchase_for_invoice_line(invoice_line)
                    if purchase and purchase in purchases:
                        matching.append(invoice_line)
                candidates = matching
                purchase_matched = True
        if not purchase_matched and our_order_number:
            matching = []
            for invoice_line in candidates:
                purchase = purchase_for_invoice_line(invoice_line)
                if purchase and normalize(purchase.number) == our_order_number:
                    matching.append(invoice_line)
            if matching:
                candidates = matching
        elif party_order_number:
            matching = []
            for invoice_line in candidates:
                purchase = purchase_for_invoice_line(invoice_line)
                if purchase and normalize(purchase.reference) == party_order_number:
                    matching.append(invoice_line)
            if matching:
                candidates = matching
        elif party_shipment_number:
            matching = []
            for invoice_line in candidates:
                shipment = shipment_for_invoice_line(invoice_line)
                if shipment and normalize(shipment.reference) == party_shipment_number:
                    matching.append(invoice_line)
            if matching:
                candidates = matching

        used = set()
        for line in lines:
            invoice_line = getattr(line, 'invoice_line', None)
            if invoice_line:
                used.add(invoice_line.id)

        for line in lines:
            if (getattr(line, 'group', None)
                    or getattr(line, 'invoice_line', None)):
                continue
            line_candidates = line.get_line_candidates([
                    invoice_line for invoice_line in candidates
                    if invoice_line.id not in used])
            if not line_candidates:
                continue
            issue_date = tools.to_date(data.get('issue_date')) or date.today()
            line_candidates.sort(key=lambda invoice_line: (
                    abs(((getattr(purchase_for_invoice_line(invoice_line),
                                    'purchase_date', None)
                                or getattr(shipment_for_invoice_line(invoice_line),
                                    'effective_date', None)
                                or issue_date) - issue_date).days),
                    invoice_line.id))
            line.invoice_line = line_candidates[0]
            used.add(line_candidates[0].id)

    def get_rec_name(self, name):
        parts = []
        if self.product:
            parts.append(self.product.rec_name)
        if self.amount is not None:
            parts.append(str(self.amount))
        return ' — '.join(parts) or super().get_rec_name(name)

    @classmethod
    def search_rec_name(cls, name, clause):
        return [('product.rec_name', *clause[1:])]


class InvoiceDossier(Wizard):
    __name__ = 'invoice.dossier'

    start_state = 'open_'
    open_ = StateAction('office.action_attachment')

    def do_open_(self, action):
        pool = Pool()

        try:
            SaleLine = pool.get('sale.line')
        except KeyError:
            SaleLine = None
        try:
            PurchaseLine = pool.get('purchase.line')
        except KeyError:
            PurchaseLine = None
        try:
            InvoiceLineStockMove = pool.get('account.invoice.line-stock.move')
        except KeyError:
            InvoiceLineStockMove = None

        invoice = self.record

        resources = set()
        resources.add(str(invoice))
        lines = []
        for line in invoice.lines:
            lines.append(line.id)
            if line.origin:
                if PurchaseLine and isinstance(line.origin, PurchaseLine):
                    resources.add(str(line.origin.purchase))
                if SaleLine and isinstance(line.origin, SaleLine):
                    resources.add(str(line.origin.sale))

        if InvoiceLineStockMove:
            invoice_stocks = InvoiceLineStockMove.search([
                ('invoice_line', 'in', lines),
                ])
            for invoice_stock in invoice_stocks:
                shipment = invoice_stock.stock_move.shipment
                if shipment:
                    resources.add(str(shipment))

        sub_domain = []
        for resource in resources:
            sub_domain.append(resource)

        domain = [('resource', 'in', sub_domain)]
        action['pyson_domain'] = PYSONEncoder().encode(domain)
        return action, {}

    def transition_open_(self):
        return 'end'
