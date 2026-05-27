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


class SapMigrationJournal(models.Model):
    _name = 'sap.migration.journal'
    _description = 'SAP Journal Migration Log'
    _rec_name = 'sap_journal_code'
    _order = 'write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_journal_code = fields.Char('SAP Journal Code', required=True, index=True)
    sap_journal_name = fields.Char('SAP Journal Name')
    sap_journal_type = fields.Char('SAP Journal Type')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_journal_id = fields.Many2one('account.journal', 'Odoo Journal', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_journal_code_uniq', 'unique(sap_journal_code)', 'SAP Journal Code must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            sap_code = rec.get('JournalCode') or rec.get('Code')
            if not sap_code:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_journal_code', '=', sap_code)], limit=1)
                if existing:
                    existing._update_from_sap(rec)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP journal %s error: %s', sap_code, e)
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
        return {
            'sap_journal_code': data.get('JournalCode') or data.get('Code', ''),
            'sap_journal_name': data.get('JournalName') or data.get('Name', ''),
            'sap_journal_type': data.get('JournalType') or data.get('Type', ''),
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_odoo_vals(self):
        """Map SAP journal to account.journal vals."""
        self.ensure_one()
        # TODO: map SAP journal types to Odoo journal types
        # SAP types examples: jePurchase, jeSales, jeCash, jeBank, jeGeneral
        type_map = {
            'jeSales': 'sale',
            'jePurchase': 'purchase',
            'jeCash': 'cash',
            'jeBank': 'bank',
        }
        journal_type = type_map.get(self.sap_journal_type, 'general')
        return {
            'name': self.sap_journal_name or self.sap_journal_code,
            'code': self.sap_journal_code[:5],
            'type': journal_type,
        }

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_journal_id:
                self.odoo_journal_id.write(vals)
            else:
                journal = self.env['account.journal'].create(vals)
                self.odoo_journal_id = journal.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Journal %s migration failed: %s', self.sap_journal_code, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_journal(self):
        self.ensure_one()
        if not self.odoo_journal_id:
            raise UserError(_('No Odoo journal linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.journal',
            'res_id': self.odoo_journal_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
