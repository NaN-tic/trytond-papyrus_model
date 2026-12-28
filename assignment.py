import logging
from collections import defaultdict
from decimal import Decimal

from sql import Null

from trytond.exceptions import UserError
from trytond.i18n import gettext
from trytond.model import ModelSQL, ModelView, fields
from trytond.pool import Pool, PoolMeta
from trytond.pyson import Bool, Eval
from trytond.transaction import Transaction
from trytond.wizard import Button, StateTransition, StateView, Wizard


logger = logging.getLogger(__name__)


class InvoiceLine(metaclass=PoolMeta):
    __name__ = 'account.invoice.line'

    papyrus_group = fields.Many2One('papyrus.invoice.line.group',
        'Papyrus Group', ondelete='SET NULL', readonly=True)

    @classmethod
    def validate_fields(cls, lines, field_names):
        super().validate_fields(lines, field_names)
        if field_names and not {'invoice', 'papyrus_group'} & field_names:
            return
        for line in lines:
            if (line.papyrus_group and line.invoice
                    and line.invoice != line.papyrus_group.invoice):
                raise UserError(gettext('papyrus_model.msg_invalid_assignment'))

    @classmethod
    def copy(cls, lines, default=None):
        default = (default or {}).copy()
        default['papyrus_group'] = None
        return super().copy(lines, default=default)


class LineGroup(ModelSQL, ModelView):
    "Papyrus Invoice Line Group"
    __name__ = 'papyrus.invoice.line.group'

    invoice = fields.Many2One('account.invoice', 'Invoice', required=True,
        ondelete='CASCADE', readonly=True)
    papyrus_lines = fields.One2Many('papyrus.invoice.line', 'group',
        'Papyrus Lines', readonly=True)
    invoice_lines = fields.One2Many('account.invoice.line', 'papyrus_group',
        'Invoice Lines', readonly=True)
    papyrus_amount = fields.Function(fields.Numeric('Papyrus Amount'),
        'get_amounts')
    invoice_amount = fields.Function(fields.Numeric('Invoice Amount'),
        'get_amounts')
    amount_matches = fields.Function(fields.Boolean('Amount Matches'),
        'get_amounts')

    @classmethod
    def __register__(cls, module_name):
        super().__register__(module_name)
        pool = Pool()
        Line = pool.get('papyrus.invoice.line')
        handler = Line.__table_handler__(module_name)
        if not handler.column_exist('invoice_line'):
            return
        # All Papyrus lines sharing the old link belong to the same group.
        cursor = Transaction().connection.cursor()
        line = Line.__table__()
        target = pool.get('account.invoice.line').__table__()
        cursor.execute(*line.join(target, 'LEFT',
                condition=line.invoice_line == target.id).select(
                line.id, line.invoice, line.invoice_line, target.invoice,
                where=line.invoice_line != Null))
        links = defaultdict(list)
        for line_id, invoice, invoice_line, actual_invoice in cursor:
            if actual_invoice != invoice:
                logger.warning(
                    'Skipping Papyrus line %s (invoice %s): invoice line %s '
                    'belongs to invoice %s', line_id, invoice, invoice_line,
                    actual_invoice)
                continue
            links[invoice, invoice_line].append(line_id)
        if links:
            groups = cls.create([{'invoice': invoice} for invoice, _ in links])
            for group, ((_, invoice_line), ids) in zip(groups, links.items()):
                cursor.execute(*line.update([line.group], [group.id],
                        where=line.id.in_(ids)))
                cursor.execute(*target.update([target.papyrus_group],
                        [group.id], where=target.id == invoice_line))
        handler.drop_column('invoice_line')

    def get_amounts(self, names):
        Document = Pool().get('papyrus.document')
        papyrus = sum((l.amount or 0 for l in self.papyrus_lines), Decimal(0))
        invoice = sum((l.amount for l in self.invoice_lines), Decimal(0))
        return {'papyrus_amount': papyrus, 'invoice_amount': invoice,
            'amount_matches': Document.amounts_match(papyrus, invoice)}

    def get_rec_name(self, name):
        return '%s: %s / %s' % (self.id, self.papyrus_amount,
            self.invoice_amount)


class AssignStart(ModelView):
    "Assign Invoice Lines"
    __name__ = 'papyrus.invoice.assign.start'

    invoice = fields.Many2One('account.invoice', 'Invoice', readonly=True)
    papyrus_lines = fields.Many2Many('papyrus.invoice.line', None, None,
        'Papyrus Lines', domain=[('invoice', '=', Eval('invoice', -1)),
            ('group', '=', None)])
    product = fields.Many2One('product.product', 'Product')
    purchase = fields.Char('Purchase Number or Reference')
    shipment = fields.Char('Shipment Number or Reference')
    available = fields.Function(fields.Many2Many('account.invoice.line',
            None, None, 'Available Lines'), 'on_change_with_available')
    invoice_lines = fields.Many2Many('account.invoice.line', None, None,
        'Invoice Lines', domain=[('id', 'in', Eval('available', []))])
    papyrus_amount = fields.Numeric('Papyrus Amount', readonly=True)
    invoice_amount = fields.Numeric('Invoice Amount', readonly=True)
    difference = fields.Numeric('Difference', readonly=True)

    @fields.depends('invoice', 'product', 'purchase', 'shipment')
    def on_change_with_available(self, name=None):
        InvoiceLine = Pool().get('account.invoice.line')
        if not self.invoice:
            return []
        invoice = self.invoice
        domain = [('type', '=', 'line'), ('papyrus_group', '=', None),
            ('company', '=', invoice.company.id),
            ('currency', '=', invoice.currency.id),
            ['OR', ('invoice', '=', invoice.id),
                ['AND', ('invoice', '=', None),
                    ('party', '=', invoice.party.id),
                    ('invoice_type', '=', invoice.type)]]]
        if self.product:
            domain.append(('product', '=', self.product.id))
        if not self.purchase and not self.shipment:
            return [l.id for l in InvoiceLine.search(domain)]
        available = []
        for line in InvoiceLine.search(domain):
            moves = getattr(line, 'stock_moves', [])
            if self.purchase:
                origins = [line.origin] + [move.origin for move in moves]
                purchases = [getattr(o, 'purchase', None) for o in origins]
                if not any(p and self.purchase in (p.number, p.reference)
                        for p in purchases):
                    continue
            if self.shipment and not any(m.shipment and self.shipment in (
                        m.shipment.number,
                        getattr(m.shipment, 'reference', None)) for m in moves):
                continue
            available.append(line.id)
        return available

    @fields.depends('papyrus_lines', 'invoice_lines')
    def on_change_papyrus_lines(self):
        self.papyrus_amount = sum((l.amount or 0 for l in self.papyrus_lines),
            Decimal(0))
        self.invoice_amount = sum((l.amount for l in self.invoice_lines),
            Decimal(0))
        self.difference = self.papyrus_amount - self.invoice_amount

    on_change_invoice_lines = on_change_papyrus_lines


class Assign(Wizard):
    "Assign Invoice Lines"
    __name__ = 'papyrus.invoice.assign'

    start = StateView('papyrus.invoice.assign.start',
        'papyrus_model.assign_start_form', [
            Button('Cancel', 'end', 'tryton-cancel'),
            Button('Assign by Product', 'automatic', 'tryton-launch', states={
                    'readonly': ~Bool(Eval('papyrus_lines'))
                    | ~Bool(Eval('invoice_lines'))}),
            Button('Assign', 'assign', 'tryton-add', states={
                    'readonly': ~Bool(Eval('papyrus_lines'))
                    | ~Bool(Eval('invoice_lines'))}),
            ])
    assign = StateTransition()
    automatic = StateTransition()

    def default_start(self, fields):
        Start = Pool().get('papyrus.invoice.assign.start')
        selected = Transaction().context.get('selected_relations', {})
        ids = set(selected.get('papyrus_lines', []))
        lines = [line for line in self.record.papyrus_lines
            if line.id in ids and not line.group] if ids else []
        start = Start(invoice=self.record, papyrus_lines=lines, invoice_lines=[])
        start.on_change_papyrus_lines()
        return {'invoice': self.record.id,
            'papyrus_lines': [line.id for line in lines],
            'available': start.on_change_with_available(),
            'invoice_lines': [], 'product': None, 'purchase': None,
            'shipment': None, 'papyrus_amount': start.papyrus_amount,
            'invoice_amount': start.invoice_amount,
            'difference': start.difference}

    def check_invoice(self):
        if (self.model.__name__ != 'account.invoice'
                or self.record.state != 'draft' or not self.record.document):
            raise UserError(gettext('papyrus_model.msg_invalid_assignment'))
        self.record.lock()

    def transition_automatic(self):
        return self.transition_assign(by_product=True)

    def transition_assign(self, by_product=False):
        pool = Pool()
        Group = pool.get('papyrus.invoice.line.group')
        InvoiceLine = pool.get('account.invoice.line')
        self.check_invoice()
        lines = self.start.papyrus_lines
        targets = self.start.invoice_lines
        InvoiceLine.lock(targets)
        available = set(self.start.on_change_with_available())
        if (self.start.invoice != self.record or not lines or not targets
                or any(l.invoice != self.record or l.group for l in lines)
                or any(l.id not in available for l in targets)):
            raise UserError(gettext('papyrus_model.msg_invalid_assignment'))
        papyrus = defaultdict(list)
        invoices = defaultdict(list)
        for line in lines:
            if not by_product or line.product:
                papyrus[line.product if by_product else None].append(line.id)
        for line in targets:
            invoices[line.product if by_product else None].append(line.id)
        values = [{'invoice': self.record.id,
                'papyrus_lines': [('add', ids)],
                'invoice_lines': [('add', invoices[key])]}
            for key, ids in papyrus.items() if key in invoices]
        if not values:
            raise UserError(gettext('papyrus_model.msg_no_product_match'))
        Group.create(values)
        return 'end'
