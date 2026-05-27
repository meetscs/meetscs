import json
import logging

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

MIGRATION_STATE = [
    ('new', 'New'),
    ('done', 'Migrated'),
    ('error', 'Error'),
    ('skipped', 'Skipped'),
]


class SapMigrationPayment(models.Model):
    _name = 'sap.migration.payment'
    _description = 'SAP Payment Migration Log'
    _rec_name = 'sap_doc_num'
    _order = 'sap_doc_date desc, write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_doc_num = fields.Char('SAP Doc Number', required=True, index=True)
    sap_doc_date = fields.Date('Payment Date')
    sap_partner_code = fields.Char('Partner Code')
    sap_partner_name = fields.Char('Partner Name')
    sap_payment_type = fields.Selection([
        ('inbound', 'Inbound (Customer)'),
        ('outbound', 'Outbound (Vendor)'),
    ], 'Payment Type', default='inbound')
    sap_amount = fields.Float('Amount')
    sap_currency_code = fields.Char('Currency Code')
    sap_journal_code = fields.Char('Payment Means / Journal')
    sap_ref = fields.Char('Reference')
    sap_remarks = fields.Text('Remarks')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_payment_id = fields.Many2one('account.payment', 'Odoo Payment', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_doc_num_uniq', 'unique(sap_doc_num)', 'SAP Document Number must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            sap_num = str(rec.get('DocNum') or rec.get('DocEntry') or '')
            if not sap_num:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_doc_num', '=', sap_num)], limit=1)
                if existing:
                    existing._update_from_sap(rec)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP payment %s error: %s', sap_num, e)
                result['errors'] += 1
        return result

    @api.model
    def _create_from_sap(self, data):
        rec = self.create(self._map_staging(data))
        rec._migrate_to_odoo()
        return rec

    def _update_from_sap(self, data):
        self.ensure_one()
        self.write(self._map_staging(data))
        self._migrate_to_odoo()

    @api.model
    def _map_staging(self, data):
        # TODO: update field keys once real SAP payment response is confirmed
        # SAP payment types: rCustomer (inbound), rSupplier (outbound)
        pay_type_raw = data.get('PaymentType') or data.get('CardType', '')
        pay_type = 'outbound' if 'supplier' in pay_type_raw.lower() else 'inbound'
        return {
            'sap_doc_num': str(data.get('DocNum') or data.get('DocEntry', '')),
            'sap_doc_date': data.get('DocDate'),
            'sap_partner_code': data.get('CardCode', ''),
            'sap_partner_name': data.get('CardName', ''),
            'sap_payment_type': pay_type,
            'sap_amount': data.get('CashSum') or data.get('DocTotal', 0.0) or 0.0,
            'sap_currency_code': data.get('DocCurrency', ''),
            'sap_journal_code': data.get('CashAccount') or data.get('BankAccount', ''),
            'sap_ref': data.get('Remarks') or data.get('Reference', ''),
            'sap_remarks': data.get('Memo') or data.get('Comments', ''),
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_odoo_vals(self):
        """Map SAP payment to account.payment vals."""
        self.ensure_one()
        partner = self.env['res.partner'].search(
            [('ref', '=', self.sap_partner_code)], limit=1)
        # Find journal by SAP journal code
        journal = self.env['account.journal'].search(
            [('code', '=', self.sap_journal_code)], limit=1)
        if not journal:
            journal = self.env['account.journal'].search(
                [('type', 'in', ('bank', 'cash'))], limit=1)
        vals = {
            'payment_type': self.sap_payment_type,
            'partner_type': 'customer' if self.sap_payment_type == 'inbound' else 'supplier',
            'partner_id': partner.id if partner else False,
            'amount': self.sap_amount,
            'date': self.sap_doc_date,
            'ref': self.sap_ref,
            'memo': self.sap_remarks,
            'journal_id': journal.id if journal else False,
            # TODO: map currency
        }
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_payment_id:
                if self.odoo_payment_id.state == 'draft':
                    self.odoo_payment_id.write(vals)
            else:
                payment = self.env['account.payment'].create(vals)
                self.odoo_payment_id = payment.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Payment %s migration failed: %s', self.sap_doc_num, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_payment(self):
        self.ensure_one()
        if not self.odoo_payment_id:
            raise UserError(_('No Odoo payment linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.payment',
            'res_id': self.odoo_payment_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
