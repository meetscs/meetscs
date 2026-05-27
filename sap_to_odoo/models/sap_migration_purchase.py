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


class SapMigrationPurchase(models.Model):
    _name = 'sap.migration.purchase'
    _description = 'SAP Purchase Order Migration Log'
    _rec_name = 'sap_doc_num'
    _order = 'sap_doc_date desc, write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_doc_num = fields.Char('SAP Doc Number', required=True, index=True)
    sap_doc_date = fields.Date('Document Date')
    sap_delivery_date = fields.Date('Expected Delivery')
    sap_vendor_code = fields.Char('Vendor Code')
    sap_vendor_name = fields.Char('Vendor Name')
    sap_doc_total = fields.Float('Document Total')
    sap_tax_total = fields.Float('Tax Total')
    sap_currency_code = fields.Char('Currency Code')
    sap_status = fields.Char('SAP Status')
    sap_remarks = fields.Text('Remarks')
    sap_lines = fields.Text('SAP Lines (JSON)')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_purchase_id = fields.Many2one('purchase.order', 'Odoo Purchase Order',
                                       ondelete='set null')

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
                _logger.error('SAP purchase %s error: %s', sap_num, e)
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
        # TODO: update field keys once real SAP PO response is confirmed
        return {
            'sap_doc_num': str(data.get('DocNum') or data.get('DocEntry', '')),
            'sap_doc_date': data.get('DocDate'),
            'sap_delivery_date': data.get('DocDueDate') or data.get('ExpectedDate'),
            'sap_vendor_code': data.get('CardCode', ''),
            'sap_vendor_name': data.get('CardName', ''),
            'sap_doc_total': data.get('DocTotal', 0.0) or 0.0,
            'sap_tax_total': data.get('VatSum', 0.0) or 0.0,
            'sap_currency_code': data.get('DocCurrency', ''),
            'sap_status': data.get('DocumentStatus', ''),
            'sap_remarks': data.get('Comments', ''),
            'sap_lines': json.dumps(data.get('DocumentLines', []), indent=2),
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_order_lines(self):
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
                'product_qty': ln.get('Quantity', 1.0) or 1.0,
                'price_unit': ln.get('UnitPrice', 0.0) or 0.0,
                'date_planned': self.sap_delivery_date or fields.Date.today(),
            }
            if product:
                line_vals['product_id'] = product.id
            lines.append((0, 0, line_vals))
        return lines

    def _prepare_odoo_vals(self):
        """Map SAP purchase order to purchase.order vals."""
        self.ensure_one()
        partner = self.env['res.partner'].search(
            [('ref', '=', self.sap_vendor_code)], limit=1)
        vals = {
            'partner_id': partner.id if partner else False,
            'date_order': self.sap_doc_date,
            'notes': self.sap_remarks,
            'order_line': self._prepare_order_lines(),
            # TODO: map currency, fiscal position, payment terms
        }
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_purchase_id:
                self.odoo_purchase_id.write(
                    {k: v for k, v in vals.items() if k != 'order_line'})
            else:
                po = self.env['purchase.order'].create(vals)
                self.odoo_purchase_id = po.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Purchase %s migration failed: %s', self.sap_doc_num, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_purchase(self):
        self.ensure_one()
        if not self.odoo_purchase_id:
            raise UserError(_('No Odoo purchase order linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'purchase.order',
            'res_id': self.odoo_purchase_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
