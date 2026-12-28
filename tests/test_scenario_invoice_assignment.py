import unittest
from datetime import date
from decimal import Decimal

from proteus import Model, Wizard
from trytond.modules.account.tests.tools import (
    create_chart, create_fiscalyear, get_accounts)
from trytond.modules.account_invoice.tests.tools import (
    set_fiscalyear_invoice_sequences)
from trytond.modules.company.tests.tools import create_company, get_company
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules


class TestInvoiceAssignment(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):
        activate_modules(['papyrus_model', 'account_invoice'])
        create_company()
        company = get_company()
        fiscalyear = set_fiscalyear_invoice_sequences(create_fiscalyear(company))
        fiscalyear.click('create_period')
        create_chart(company)
        accounts = get_accounts(company)
        Party = Model.get('party.party')
        party = Party(name='Supplier', account_payable=accounts['payable'])
        party.save()
        Sequence = Model.get('ir.sequence')
        SequenceType = Model.get('ir.sequence.type')
        sequence_type, = SequenceType.find([('name', '=', 'Papyrus Document')])
        sequence = Sequence(name='Documents', sequence_type=sequence_type,
            company=company)
        sequence.save()
        Queue = Model.get('papyrus.queue')
        queue = Queue(name='Invoices', type='document', model_type='invoice',
            company=company, document_sequence=sequence, source_directory='.',
            storage_directory='.', scheduler=False)
        queue.save()
        Document = Model.get('papyrus.document')
        document = Document(queue=queue, model_type='invoice')
        document.save()
        Invoice = Model.get('account.invoice')
        invoice = Invoice(type='in', party=party, document=document,
            invoice_date=date.today(), reference='Supplier 001',
            papyrus_name='Extracted supplier',
            papyrus_untaxed_amount=Decimal('121'),
            papyrus_total_amount=Decimal('121'))
        invoice.save()
        Line = Model.get('papyrus.invoice.line')
        lines = [Line(invoice=invoice, description=name, amount=Decimal('55'))
            for name in ['A', 'B']]
        Line.save(lines)
        invoice.reload()
        invoice.click('create_lines')
        self.assertFalse(invoice.lines)

        InvoiceLine = Model.get('account.invoice.line')
        targets = [InvoiceLine(invoice_type='in', party=party,
                account=accounts['expense'], quantity=1, unit_price=Decimal('1'),
                sequence=i, description=str(i)) for i in range(100)]
        InvoiceLine.save(targets)
        selection = {'selected_relations': {
                'papyrus_lines': [line.id for line in lines]}}
        wizard = Wizard('papyrus.invoice.assign', [invoice], context=selection)
        self.assertEqual(set(wizard.form.available), set(targets))
        self.assertEqual(set(wizard.form.papyrus_lines), set(lines))
        self.assertEqual(wizard.form.papyrus_amount, Decimal('110'))
        self.assertEqual(wizard.form.difference, Decimal('110'))
        wizard.form.invoice_lines.extend(targets)
        self.assertEqual(wizard.form.difference, Decimal('10'))
        wizard.execute('assign')
        self.assertEqual(wizard.state, wizard.end_state)
        wizard = Wizard('papyrus.invoice.assign', [invoice], context=selection)
        self.assertFalse(wizard.form.available)
        self.assertFalse(wizard.form.papyrus_lines)
        invoice.reload()
        self.assertFalse(invoice.lines)
        first, second = invoice.papyrus_lines
        self.assertEqual(first.group, second.group)
        self.assertFalse(first.group.amount_matches)
        self.assertEqual(first.group.invoice_amount, Decimal('100'))
        self.assertEqual(first.group.papyrus_amount, Decimal('110'))
        wizard.execute('end')
        first.click('unassign')
        invoice.reload()
        self.assertFalse(any(l.group for l in invoice.papyrus_lines))
        wizard = Wizard('papyrus.invoice.assign', [invoice])
        self.assertEqual(set(wizard.form.available), set(targets))
        self.assertFalse(wizard.form.papyrus_lines)
        wizard.form.papyrus_lines.extend(Line(l.id) for l in lines)
        wizard.form.invoice_lines.extend(InvoiceLine(l.id) for l in targets)
        wizard.execute('assign')
        self.assertEqual(wizard.state, wizard.end_state)
        invoice.reload()
        invoice.click('create_lines')
        invoice.click('create_lines')
        self.assertEqual(set(invoice.lines), set(targets))
        self.assertEqual(invoice.untaxed_amount, Decimal('100'))
        for line in invoice.lines:
            self.assertEqual(line.sequence, int(line.description))
            self.assertEqual(line.unit_price, Decimal('1'))

        # Mix a single product match and a new line with the existing group.
        Category = Model.get('product.category')
        category = Category(name='Goods', accounting=True,
            account_expense=accounts['expense'],
            account_revenue=accounts['revenue'])
        category.save()
        Uom = Model.get('product.uom')
        unit, = Uom.find([('name', '=', 'Unit')])
        Template = Model.get('product.template')
        template = Template(name='Product', type='goods', default_uom=unit,
            account_category=category)
        template.save()
        product, = template.products
        single = Line(invoice=invoice, product=product, quantity=2,
            unit_price=Decimal('2'), amount=Decimal('4'))
        single.save()
        target = InvoiceLine(invoice_type='in', party=party, product=product,
            quantity=2, unit_price=Decimal('3'))
        target.save()
        wizard = Wizard('papyrus.invoice.assign', [invoice], context={
                'selected_relations': {'papyrus_lines': [first.id, single.id]}})
        self.assertEqual(list(wizard.form.available), [target])
        self.assertEqual(list(wizard.form.papyrus_lines), [single])
        self.assertEqual(wizard.form.papyrus_amount, Decimal('4'))
        wizard.form.invoice_lines.append(target)
        wizard.execute('automatic')
        self.assertEqual(wizard.state, wizard.end_state)
        new = Line(invoice=invoice, product=product, quantity=1,
            unit_price=Decimal('7'), amount=Decimal('7'))
        new.save()
        invoice.reload()
        invoice.click('create_lines')
        invoice.click('create_lines')
        single.reload()
        new.reload()
        self.assertEqual(single.invoice_line, target)
        self.assertEqual(single.invoice_line.unit_price, Decimal('3'))
        self.assertEqual(new.invoice_line.unit_price, Decimal('7'))
        self.assertEqual(len(invoice.lines), 102)
        self.assertEqual(invoice.untaxed_amount, Decimal('113'))
        invoice.click('post')
        self.assertEqual(invoice.state, 'posted')

        duplicate, = invoice.duplicate()
        self.assertIsNone(duplicate.document)
        self.assertIsNone(duplicate.papyrus_name)
        self.assertIsNone(duplicate.papyrus_untaxed_amount)
        self.assertIsNone(duplicate.papyrus_total_amount)
        self.assertFalse(duplicate.papyrus_lines)
        self.assertEqual(len(duplicate.lines), 102)
        self.assertFalse(any(l.papyrus_group for l in duplicate.lines))
        invoice.reload()
        self.assertEqual(invoice.document, document)
        self.assertTrue(all(l.papyrus_group for l in invoice.lines))
