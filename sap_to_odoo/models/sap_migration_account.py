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


class SapMigrationAccount(models.Model):
    _name = 'sap.migration.account'
    _description = 'SAP Account Migration Log'
    _rec_name = 'sap_account_code'
    _order = 'write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_account_code = fields.Char('SAP Account Code', required=True, index=True)
    sap_account_name = fields.Char('SAP Account Name')
    sap_account_type = fields.Char('SAP Account Type')
    sap_currency_code = fields.Char('Currency Code')
    sap_balance = fields.Float('Balance')
    sap_active = fields.Boolean('Active in SAP', default=True)
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_account_id = fields.Many2one('account.account', 'Odoo Account', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_account_code_uniq', 'unique(sap_account_code)', 'SAP Account Code must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            # TODO: adjust key once SAP accounts API response is known
            sap_code = rec.get('AccountCode') or rec.get('Code')
            if not sap_code:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_account_code', '=', sap_code)], limit=1)
                if existing:
                    existing._update_from_sap(rec)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP account %s error: %s', sap_code, e)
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
        # TODO: update field keys once real SAP response is confirmed
        return {
            'sap_account_code': data.get('AccountCode') or data.get('Code', ''),
            'sap_account_name': data.get('AccountName') or data.get('Name', ''),
            'sap_account_type': data.get('AccountType', ''),
            'sap_currency_code': data.get('Currency', ''),
            'sap_balance': data.get('Balance', 0.0) or 0.0,
            'sap_active': data.get('Active', 'tYES') == 'tYES',
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_odoo_vals(self):
        """Map SAP account fields to account.account vals."""
        self.ensure_one()
        # TODO: map SAP account type to Odoo account_type once mapping table is agreed
        # Possible SAP types: seAssets, seLiabilities, seEquity, seRevenues, seExpenses
        account_type_map = {
            'seAssets': 'asset_current',
            'seLiabilities': 'liability_current',
            'seEquity': 'equity',
            'seRevenues': 'income',
            'seExpenses': 'expense',
        }
        account_type = account_type_map.get(self.sap_account_type, 'asset_current')
        vals = {
            'code': self.sap_account_code,
            'name': self.sap_account_name or self.sap_account_code,
            'account_type': account_type,
            'active': self.sap_active,
        }
        # TODO: map sap_currency_code → res.currency
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_account_id:
                self.odoo_account_id.write(vals)
            else:
                account = self.env['account.account'].create(vals)
                self.odoo_account_id = account.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Account %s migration failed: %s', self.sap_account_code, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_account(self):
        self.ensure_one()
        if not self.odoo_account_id:
            raise UserError(_('No Odoo account linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.account',
            'res_id': self.odoo_account_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
