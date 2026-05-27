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
PARTNER_TYPE = [
    ('customer', 'Customer'),
    ('vendor', 'Vendor'),
    ('both', 'Customer & Vendor'),
]


class SapMigrationPartner(models.Model):
    _name = 'sap.migration.partner'
    _description = 'SAP Customer / Vendor Migration Log'
    _rec_name = 'sap_partner_code'
    _order = 'write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_partner_code = fields.Char('SAP Code', required=True, index=True)
    sap_partner_name = fields.Char('SAP Name')
    sap_partner_type = fields.Selection(PARTNER_TYPE, 'Partner Type', default='customer')
    sap_phone = fields.Char('Phone')
    sap_mobile = fields.Char('Mobile')
    sap_email = fields.Char('Email')
    sap_website = fields.Char('Website')
    sap_street = fields.Char('Street')
    sap_city = fields.Char('City')
    sap_state = fields.Char('State / Province')
    sap_zip = fields.Char('ZIP')
    sap_country_code = fields.Char('Country Code')
    sap_currency_code = fields.Char('Currency Code')
    sap_balance = fields.Float('Balance')
    sap_credit_limit = fields.Float('Credit Limit')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_partner_id = fields.Many2one('res.partner', 'Odoo Partner', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_partner_code_uniq', 'unique(sap_partner_code)',
         'SAP Partner Code must be unique.'),
    ]

    @api.model
    def process_sap_data(self, records, partner_type='customer'):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            # TODO: adjust key once SAP API response is confirmed
            sap_code = rec.get('CardCode') or rec.get('Code')
            if not sap_code:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_partner_code', '=', sap_code)], limit=1)
                if existing:
                    existing._update_from_sap(rec, partner_type)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec, partner_type)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP partner %s error: %s', sap_code, e)
                result['errors'] += 1
        return result

    @api.model
    def _create_from_sap(self, data, partner_type='customer'):
        rec = self.create(self._map_staging(data, partner_type))
        rec._migrate_to_odoo()
        return rec

    def _update_from_sap(self, data, partner_type='customer'):
        self.ensure_one()
        self.write(self._map_staging(data, partner_type))
        self._migrate_to_odoo()

    @api.model
    def _map_staging(self, data, partner_type='customer'):
        # TODO: update field keys once real SAP response is confirmed
        return {
            'sap_partner_code': data.get('CardCode') or data.get('Code', ''),
            'sap_partner_name': data.get('CardName') or data.get('Name', ''),
            'sap_partner_type': partner_type,
            'sap_phone': data.get('Phone1') or data.get('Phone', ''),
            'sap_mobile': data.get('Cellular', ''),
            'sap_email': data.get('EmailAddress') or data.get('Email', ''),
            'sap_website': data.get('Website', ''),
            'sap_street': data.get('Address') or data.get('Street', ''),
            'sap_city': data.get('City', ''),
            'sap_state': data.get('State', ''),
            'sap_zip': data.get('ZipCode') or data.get('Zip', ''),
            'sap_country_code': data.get('Country', ''),
            'sap_currency_code': data.get('Currency', ''),
            'sap_balance': data.get('CurrentAccountBalance', 0.0) or 0.0,
            'sap_credit_limit': data.get('CreditLimit', 0.0) or 0.0,
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_odoo_vals(self):
        """Map SAP partner fields to res.partner vals."""
        self.ensure_one()
        vals = {
            'name': self.sap_partner_name or self.sap_partner_code,
            'ref': self.sap_partner_code,
            'phone': self.sap_phone,
            'mobile': self.sap_mobile,
            'email': self.sap_email,
            'website': self.sap_website,
            'street': self.sap_street,
            'city': self.sap_city,
            'zip': self.sap_zip,
            'customer_rank': 1 if self.sap_partner_type in ('customer', 'both') else 0,
            'supplier_rank': 1 if self.sap_partner_type in ('vendor', 'both') else 0,
            'credit_limit': self.sap_credit_limit,
        }
        # Resolve country
        if self.sap_country_code:
            country = self.env['res.country'].search(
                [('code', '=', self.sap_country_code.upper())], limit=1)
            if country:
                vals['country_id'] = country.id
        # TODO: map sap_currency_code → res.currency → property_purchase_currency_id
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_partner_id:
                self.odoo_partner_id.write(vals)
            else:
                partner = self.env['res.partner'].create(vals)
                self.odoo_partner_id = partner.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Partner %s migration failed: %s', self.sap_partner_code, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_partner(self):
        self.ensure_one()
        if not self.odoo_partner_id:
            raise UserError(_('No Odoo partner linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'res.partner',
            'res_id': self.odoo_partner_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
