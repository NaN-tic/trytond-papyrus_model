import datetime
import json
import unittest
from importlib.util import find_spec

from proteus import Model
from trytond.exceptions import UserError
from trytond.model.modelstorage import AccessError
from trytond.modules.company.tests.tools import create_company, get_company
from trytond.pool import Pool
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules
from trytond.transaction import Transaction


@unittest.skipUnless(
    find_spec('trytond.modules.nantic_connection') is not None,
    'nantic_connection is not installed')
class TestAgentInspection(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):
        from trytond.modules.nantic_connection.chat_tools import (
            LLM_CONTENT_ATTACHMENT_DESCRIPTION, UserContext, format_tag)

        config = activate_modules(
            ['papyrus_model', 'purchase', 'party_supplier', 'nantic_connection'])

        create_company()
        company = get_company()

        supplier = Model.get('party.party')(name='Supplier')
        supplier.supplier = True
        supplier.save()

        purchase = Model.get('purchase.purchase')()
        purchase.company = company
        purchase.party = supplier
        purchase.save()

        Sequence = Model.get('ir.sequence')
        SequenceType = Model.get('ir.sequence.type')
        document_sequence_type, = SequenceType.find([
                ('name', '=', 'Papyrus Document')])
        document_sequence = Sequence(
            name='Document Sequence',
            sequence_type=document_sequence_type)
        document_sequence.save()

        queue = Model.get('papyrus.queue')()
        queue.type = 'document'
        queue.name = 'Purchase Queue'
        queue.source_directory = '/tmp'
        queue.document_sequence = document_sequence
        queue.company = company
        queue.save()

        with Transaction().start(config.database_name, config.user,
                context={'company': company.id}) as transaction:
            pool = Pool()
            Document = pool.get('papyrus.document')
            DbPurchase = pool.get('purchase.purchase')
            self.assertIn('mark_inspected', Document._buttons)

            data = b'%PDF-1.4\nDocument adjunt de prova.\n%%EOF'
            document = Document(
                queue=pool.get('papyrus.queue')(queue.id),
                filename='test.pdf', data=data)
            document.save()
            with self.assertRaises(UserError):
                Document.mark_inspected([document])
            self.assertEqual(Document(document.id).state, 'pending')

            Document.write([document], {
                    'company': company.id,
                    'model_type': 'purchase',
                    'extracted_data': '{}',
                    })
            with self.assertRaises(UserError):
                Document.mark_inspected([document])
            self.assertEqual(Document(document.id).state, 'pending')

            extracted_data = json.dumps({
                    'purchase_number': 'PUR-001',
                    'line_items': [],
                    })
            Document.write([document], {
                    'company': company.id,
                    'model_type': 'purchase',
                    'extracted_data': extracted_data,
                    })
            Document.mark_inspected([document])

            document = Document(document.id)
            self.assertEqual(document.state, 'inspected')
            self.assertEqual(document.extracted_data, extracted_data)
            self.assertFalse(document.purchase)

            DbPurchase.write([DbPurchase(purchase.id)], {
                    'document': document.id,
                    })
            document = Document(document.id)
            self.assertEqual(document.get_record().id, purchase.id)

            Agent = pool.get('nantic.agent')
            agent = Agent(name='Papyrus Agent', owner=config.user,
                company=company.id, mission='Processa el document Papyrus.')
            agent.save()
            self.assertFalse(agent.papyrus_multicompany)
            self.assertIsNone(document.last_conversation)
            with transaction.set_context(current_model='papyrus.document',
                    current_record=document.id):
                for origin in ('invocation', 'trigger'):
                    with transaction.set_context(nantic_agent_conversation_origin=origin):
                        conversation = agent.create_conversation(
                            'Processa el document', datetime.datetime.now())
                    attachments = [attachment for message in conversation.messages
                        for attachment in message.attachments]
                    self.assertEqual(len(attachments), 1)
                    self.assertEqual(attachments[0].data, data)
                    self.assertEqual(attachments[0].description,
                        LLM_CONTENT_ATTACHMENT_DESCRIPTION)
                    self.assertEqual(conversation.get_source_record_reference(),
                        ('papyrus.document', document.id))
                    content, _, _, error = UserContext.execute(conversation)
                    self.assertFalse(error)
                    self.assertIn('Active model: papyrus.document', content)
                    self.assertIn('Active record: '
                        + format_tag(document, conversation=conversation), content)
                    action = Document.open_last_conversation([Document(document.id)])
                    self.assertEqual(action['type'], 'nantic.action.open_conversation')
                    self.assertEqual(action['identifier'], conversation.identifier)
                latest = conversation
                other = pool.get('res.user')(login='other', name='Other')
                other.save()
                with transaction.set_user(other.id):
                    self.assertIsNone(Document(document.id).last_conversation)
            with transaction.set_context(current_model='party.party',
                    current_record=supplier.id):
                conversation = agent.create_conversation(
                    'Processa el tercer', datetime.datetime.now())
                self.assertFalse(any(message.attachments
                    for message in conversation.messages))
            self.assertEqual(Document(document.id).last_conversation, latest)
            self.assertEqual(Document(document.id).state, 'inspected')
            other_company = pool.get('company.company')(
                party=supplier.id,
                currency=pool.get('company.company')(company.id).currency.id)
            other_company.save()
            restricted = Document(queue=pool.get('papyrus.queue')(queue.id),
                company=other_company)
            restricted.save()
            with transaction.set_context(current_model='papyrus.document',
                    current_record=restricted.id):
                with self.assertRaises(AccessError):
                    agent.create_conversation('Document restringit', datetime.datetime.now())
            Agent.write([agent], {'run_on_trigger': True})
            model, = pool.get('ir.model').search([('name', '=', 'papyrus.document')])
            trigger = pool.get('ir.trigger')(model=model, agent=agent)
            Agent.trigger_run([document, restricted], trigger)
            jobs = pool.get('ir.queue').search([
                ('model', '=', 'nantic.agent'), ('method', '=', 'run')])
            self.assertEqual(len(jobs), 2)
            self.assertEqual({job.data['context']['current_record'] for job in jobs},
                {document.id, restricted.id})
