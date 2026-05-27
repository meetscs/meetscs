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
MOVE_TYPE = [
    ('out_invoice', 'Customer Invoice'),
    ('out_refund', 'Customer Credit Note'),
    ('in_invoice', 'Vendor Bill'),
    ('in_refund', 'Vendor Debit Note'),
]


class SapMigrationInvoice(models.Model):
    _name = 'sap.migration.invoice'
    _description = 'SAP Invoice / Credit Note / Bill / Debit Note Migration Log'
    _rec_name = 'sap_doc_num'
    _order = 'sap_doc_date desc, write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_doc_num = fields.Char('SAP Doc Number', required=True, index=True)
    sap_move_type = fields.Selection(MOVE_TYPE, 'Document Type', required=True,
                                     default='out_invoice')
    sap_doc_date = fields.Date('Document Date')
    sap_due_date = fields.Date('Due Date')
    sap_partner_code = fields.Char('Partner Code')
    sap_partner_name = fields.Char('Partner Name')
    sap_doc_total = fields.Float('Document Total')
    sap_tax_total = fields.Float('Tax Total')
    sap_currency_code = fields.Char('Currency Code')
    sap_status = fields.Char('SAP Status')
    sap_ref = fields.Char('SAP Reference')
    sap_remarks = fields.Text('Remarks')
    sap_lines = fields.Text('SAP Lines (JSON)')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_move_id = fields.Many2one('account.move', 'Odoo Journal Entry', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_doc_num_move_type_uniq', 'unique(sap_doc_num, sap_move_type)',
         'SAP Doc Number + Type must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records, move_type='out_invoice'):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            sap_num = str(rec.get('DocNum') or rec.get('DocEntry') or '')
            if not sap_num:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([
                    ('sap_doc_num', '=', sap_num),
                    ('sap_move_type', '=', move_type),
                ], limit=1)
                if existing:
                    existing._update_from_sap(rec, move_type)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec, move_type)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP invoice %s error: %s', sap_num, e)
                result['errors'] += 1
        return result

    @api.model
    def _create_from_sap(self, data, move_type='out_invoice'):
        rec = self.create(self._map_staging(data, move_type))
        rec._migrate_to_odoo()
        return rec

    def _update_from_sap(self, data, move_type='out_invoice'):
        self.ensure_one()
        self.write(self._map_staging(data, move_type))
        self._migrate_to_odoo()

    @api.model
    def _map_staging(self, data, move_type='out_invoice'):
        # TODO: update field keys once real SAP invoice response is confirmed
        return {
            'sap_doc_num': str(data.get('DocNum') or data.get('DocEntry', '')),
            'sap_move_type': move_type,
            'sap_doc_date': data.get('DocDate'),
            'sap_due_date': data.get('DocDueDate') or data.get('DueDate'),
            'sap_partner_code': data.get('CardCode', ''),
            'sap_partner_name': data.get('CardName', ''),
            'sap_doc_total': data.get('DocTotal', 0.0) or 0.0,
            'sap_tax_total': data.get('VatSum', 0.0) or 0.0,
            'sap_currency_code': data.get('DocCurrency', ''),
            'sap_status': data.get('DocumentStatus', ''),
            'sap_ref': data.get('NumAtCard') or data.get('Reference', ''),
            'sap_remarks': data.get('Comments', ''),
            'sap_lines': json.dumps(data.get('DocumentLines', []), indent=2),
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_invoice_lines(self):
        self.ensure_one()
        lines = []
        try:
            sap_lines = json.loads(self.sap_lines or '[]')
        except Exception:
            return lines
        for ln in sap_lines:
            item_code = ln.get('ItemCode', '')
            product = self.env['product.product'].search(
                [('default_code', '=', item_code)], limit=1)
            line_vals = {
                'name': ln.get('ItemDescription', item_code),
                'quantity': ln.get('Quantity', 1.0) or 1.0,
                'price_unit': ln.get('UnitPrice', 0.0) or 0.0,
            }
            if product:
                line_vals['product_id'] = product.id
            lines.append((0, 0, line_vals))
        return lines

    def _prepare_odoo_vals(self):
        """Map SAP invoice/bill to account.move vals."""
        self.ensure_one()
        partner = self.env['res.partner'].search(
            [('ref', '=', self.sap_partner_code)], limit=1)
        vals = {
            'move_type': self.sap_move_type,
            'partner_id': partner.id if partner else False,
            'invoice_date': self.sap_doc_date,
            'invoice_date_due': self.sap_due_date,
            'ref': self.sap_ref,
            'narration': self.sap_remarks,
            'invoice_line_ids': self._prepare_invoice_lines(),
            # TODO: map currency, journal, payment terms
        }
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_move_id:
                if self.odoo_move_id.state == 'draft':
                    self.odoo_move_id.write(vals)
            else:
                move = self.env['account.move'].create(vals)
                self.odoo_move_id = move.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Invoice %s migration failed: %s', self.sap_doc_num, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_move(self):
        self.ensure_one()
        if not self.odoo_move_id:
            raise UserError(_('No Odoo journal entry linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'res_id': self.odoo_move_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
