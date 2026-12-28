# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from trytond.pool import Pool
from . import agent
from . import assignment
from . import configuration
from . import document
from . import invoice
from . import sale
from . import purchase
from . import stock


def register():
    module = 'papyrus_model'
    Pool.register(
        configuration.Configuration,
        document.Queue,
        document.Document,
        module=module, type_='model')
    Pool.register(
        agent.Agent,
        agent.Conversation,
        module=module, type_='model', depends=['nantic_connection'])
    Pool.register(
        invoice.Party,
        invoice.Queue,
        invoice.Document,
        invoice.Invoice,
        invoice.PapyrusInvoiceLine,
        assignment.InvoiceLine,
        assignment.LineGroup,
        assignment.AssignStart,
        module=module, type_='model', depends=['account_invoice'])
    Pool.register(
        invoice.InvoiceDossier,
        assignment.Assign,
        module=module, type_='wizard', depends=['account_invoice'])
    Pool.register(
        stock.Queue,
        stock.Document,
        stock.ShipmentIn,
        stock.PapyrusShipmentInLine,
        module=module, type_='model', depends=['stock'])
    Pool.register(
        sale.Queue,
        sale.Configuration,
        sale.Document,
        sale.Sale,
        sale.SaleLine,
        sale.SalePreviousSale,
        sale.PapyrusSaleLine,
        module=module, type_='model', depends=['sale'])
    Pool.register(
        purchase.Queue,
        purchase.Document,
        purchase.Purchase,
        purchase.PurchaseLine,
        purchase.PapyrusPurchaseLine,
        module=module, type_='model', depends=['purchase'])
