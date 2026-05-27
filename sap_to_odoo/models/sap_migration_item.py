import json
import logging

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

SAP_ITEM_TYPE = [
    ('itItems', 'Items'),
    ('itFixedAssets', 'Fixed Assets'),
    ('itLabor', 'Labor'),
    ('itTravel', 'Travel'),
]
SAP_BOOL = [('tYES', 'Yes'), ('tNO', 'No')]
MIGRATION_STATE = [
    ('new', 'New'),
    ('done', 'Migrated'),
    ('error', 'Error'),
    ('skipped', 'Skipped'),
]


class SapMigrationItem(models.Model):
    _name = 'sap.migration.item'
    _description = 'SAP Item Migration Log'
    _rec_name = 'sap_item_code'
    _order = 'write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_item_code = fields.Char('SAP Item Code', required=True, index=True)
    sap_item_name = fields.Char('SAP Item Name')
    sap_item_type = fields.Selection(SAP_ITEM_TYPE, 'SAP Item Type')
    sap_inventory_item = fields.Selection(SAP_BOOL, 'Inventory Item')
    sap_items_group_code = fields.Integer('SAP Group Code')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_product_id = fields.Many2one('product.template', 'Odoo Product', ondelete='set null')

    # ── Migration status ──────────────────────────────────────────────────────
    state = fields.Selection(MIGRATION_STATE, default='new', index=True)
    error_message = fields.Text('Error')
    migration_date = fields.Datetime('Migrated On')
    notes = fields.Text('Notes')

    _sql_constraints = [
        ('sap_item_code_uniq', 'unique(sap_item_code)', 'SAP Item Code must be unique.'),
    ]

    # ── Public API ────────────────────────────────────────────────────────────

    @api.model
    def process_sap_data(self, records):
        result = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for rec in records:
            sap_code = rec.get('ItemCode')
            if not sap_code:
                result['skipped'] += 1
                continue
            try:
                existing = self.search([('sap_item_code', '=', sap_code)], limit=1)
                if existing:
                    existing._update_from_sap(rec)
                    result['updated'] += 1
                else:
                    self._create_from_sap(rec)
                    result['created'] += 1
            except Exception as e:
                _logger.error('SAP item %s error: %s', sap_code, e)
                result['errors'] += 1
        return result

    # ── Internal helpers ──────────────────────────────────────────────────────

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
            'sap_item_code': data.get('ItemCode', ''),
            'sap_item_name': data.get('ItemName', ''),
            'sap_item_type': data.get('ItemType', False),
            'sap_inventory_item': data.get('InventoryItem', False),
            'sap_items_group_code': data.get('ItemsGroupCode') or 0,
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_odoo_vals(self):
        """Map SAP item fields to product.template create/write vals."""
        self.ensure_one()
        type_map = {
            'itItems': 'consu',
            'itFixedAssets': 'consu',
            'itLabor': 'service',
            'itTravel': 'service',
        }
        type = type_map.get(self.sap_item_type, 'consu')
        # Storable product when tracked in inventory
        if self.sap_inventory_item == 'tYES':
            type = 'product'

        vals = {
            'name': self.sap_item_name or self.sap_item_code,
            'default_code': self.sap_item_code,
            'type': type,
        }
        # TODO: map sap_items_group_code → product.category once category migration is done
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_product_id:
                self.odoo_product_id.write(vals)
            else:
                product = self.env['product.template'].create(vals)
                self.odoo_product_id = product.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Item %s migration failed: %s', self.sap_item_code, e)

    # ── UI actions ────────────────────────────────────────────────────────────

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_product(self):
        self.ensure_one()
        if not self.odoo_product_id:
            raise UserError(_('No Odoo product linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'product.template',
            'res_id': self.odoo_product_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
