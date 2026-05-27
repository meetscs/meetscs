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


class SapMigrationTax(models.Model):
    _name = 'sap.migration.tax'
    _description = 'SAP Tax Migration Log'
    _rec_name = 'sap_tax_code'
    _order = 'write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_tax_code = fields.Char('SAP Tax Code', required=True, index=True)
    sap_tax_name = fields.Char('SAP Tax Name')
    sap_rate = fields.Float('Rate (%)')
    sap_tax_type = fields.Selection([
        ('sale', 'Sales Tax'),
        ('purchase', 'Purchase Tax'),
    ], 'Tax Type', default='sale')
    sap_is_active = fields.Boolean('Active in SAP', default=True)
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_tax_id = fields.Many2one('account.tax', 'Odoo Tax', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_tax_code_uniq', 'unique(sap_tax_code)', 'SAP Tax Code must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            sap_code = rec.get('TaxCode') or rec.get('Code')
            if not sap_code:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_tax_code', '=', sap_code)], limit=1)
                if existing:
                    existing._update_from_sap(rec)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP tax %s error: %s', sap_code, e)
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
        type_raw = (data.get('TaxType') or '').lower()
        tax_type = 'purchase' if 'purchase' in type_raw or 'input' in type_raw else 'sale'
        return {
            'sap_tax_code': data.get('TaxCode') or data.get('Code', ''),
            'sap_tax_name': data.get('TaxName') or data.get('Name', ''),
            'sap_rate': data.get('Rate') or data.get('TaxRate', 0.0) or 0.0,
            'sap_tax_type': tax_type,
            'sap_is_active': data.get('IsActive', 'tYES') != 'tNO',
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_odoo_vals(self):
        """Map SAP tax to account.tax vals."""
        self.ensure_one()
        return {
            'name': self.sap_tax_name or self.sap_tax_code,
            'amount': self.sap_rate,
            'amount_type': 'percent',
            'type_tax_use': self.sap_tax_type,
            'active': self.sap_is_active,
            'description': self.sap_tax_code,
        }

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_tax_id:
                self.odoo_tax_id.write(vals)
            else:
                tax = self.env['account.tax'].create(vals)
                self.odoo_tax_id = tax.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Tax %s migration failed: %s', self.sap_tax_code, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_tax(self):
        self.ensure_one()
        if not self.odoo_tax_id:
            raise UserError(_('No Odoo tax linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'account.tax',
            'res_id': self.odoo_tax_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
