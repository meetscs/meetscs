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


class SapMigrationJournalEntry(models.Model):
    _name = 'sap.migration.journal.entry'
    _description = 'SAP Journal Entry Migration Log'
    _rec_name = 'sap_trans_id'
    _order = 'sap_trans_date desc, write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_trans_id = fields.Char('SAP Transaction ID', required=True, index=True)
    sap_trans_date = fields.Date('Transaction Date')
    sap_due_date = fields.Date('Due Date')
    sap_memo = fields.Char('Memo / Narration')
    sap_ref_num = fields.Char('Reference Number')
    sap_series = fields.Char('Series')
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
        ('sap_trans_id_uniq', 'unique(sap_trans_id)', 'SAP Transaction ID must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            sap_id = str(rec.get('TransId') or rec.get('TransactionId') or rec.get('DocNum') or '')
            if not sap_id:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_trans_id', '=', sap_id)], limit=1)
                if existing:
                    existing._update_from_sap(rec)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP journal entry %s error: %s', sap_id, e)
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
        # TODO: update field keys once real SAP journal transaction response is confirmed
        return {
            'sap_trans_id': str(data.get('TransId') or data.get('TransactionId')
                                or data.get('DocNum', '')),
            'sap_trans_date': data.get('RefDate') or data.get('TransDate'),
            'sap_due_date': data.get('DueDate'),
            'sap_memo': data.get('Memo') or data.get('Narration', ''),
            'sap_ref_num': data.get('Ref1') or data.get('RefNum', ''),
            'sap_series': str(data.get('Series', '')),
            'sap_lines': json.dumps(data.get('JournalEntryLines', []), indent=2),
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_move_lines(self):
        self.ensure_one()
        lines = []
        try:
            sap_lines = json.loads(self.sap_lines or '[]')
        except Exception:
            return lines
        for ln in sap_lines:
            account_code = ln.get('AccountCode', '')
            account = self.env['account.account'].search(
                [('code', '=', account_code)], limit=1)
            debit = ln.get('Debit', 0.0) or 0.0
            credit = ln.get('Credit', 0.0) or 0.0
            line_vals = {
                'name': ln.get('LineMemo') or self.sap_memo or '/',
                'account_id': account.id if account else False,
                'debit': debit,
                'credit': credit,
                # TODO: map partner, currency, analytic
            }
            lines.append((0, 0, line_vals))
        return lines

    def _prepare_odoo_vals(self):
        """Map SAP journal transaction to account.move (entry) vals."""
        self.ensure_one()
        # Find a general journal — TODO: map sap_series to specific journal
        journal = self.env['account.journal'].search(
            [('type', '=', 'general')], limit=1)
        vals = {
            'move_type': 'entry',
            'date': self.sap_trans_date,
            'invoice_date_due': self.sap_due_date,
            'ref': self.sap_ref_num,
            'narration': self.sap_memo,
            'journal_id': journal.id if journal else False,
            'line_ids': self._prepare_move_lines(),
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
            _logger.error('Journal entry %s migration failed: %s', self.sap_trans_id, e)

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
