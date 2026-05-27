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
ENTRY_TYPE = [
    ('receipt', 'Goods Receipt'),
    ('issue', 'Goods Issue'),
    ('transfer', 'Stock Transfer'),
    ('count', 'Inventory Count'),
]


class SapMigrationInventory(models.Model):
    _name = 'sap.migration.inventory'
    _description = 'SAP Inventory Entry Migration Log'
    _rec_name = 'sap_doc_num'
    _order = 'sap_doc_date desc, write_date desc'

    # ── SAP raw fields ────────────────────────────────────────────────────────
    sap_doc_num = fields.Char('SAP Doc Number', required=True, index=True)
    sap_doc_date = fields.Date('Document Date')
    sap_entry_type = fields.Selection(ENTRY_TYPE, 'Entry Type', default='receipt')
    sap_warehouse_code = fields.Char('Warehouse Code')
    sap_from_warehouse = fields.Char('From Warehouse')
    sap_to_warehouse = fields.Char('To Warehouse')
    sap_remarks = fields.Text('Remarks')
    sap_lines = fields.Text('SAP Lines (JSON)')
    sap_raw_data = fields.Text('Raw SAP JSON')

    # ── Odoo mapping ──────────────────────────────────────────────────────────
    odoo_picking_id = fields.Many2one('stock.picking', 'Odoo Transfer', ondelete='set null')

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
                _logger.error('SAP inventory %s error: %s', sap_num, e)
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
        # TODO: update field keys once real SAP inventory response is confirmed
        # SAP object types: oGoodsReceipt, oGoodsIssue, oInventoryTransfer, oInventoryCounting
        obj_type = data.get('ObjType', '')
        entry_type_map = {
            'oGoodsReceipt': 'receipt',
            'oGoodsIssue': 'issue',
            'oInventoryTransfer': 'transfer',
            'oInventoryCounting': 'count',
        }
        return {
            'sap_doc_num': str(data.get('DocNum') or data.get('DocEntry', '')),
            'sap_doc_date': data.get('DocDate'),
            'sap_entry_type': entry_type_map.get(obj_type, 'receipt'),
            'sap_warehouse_code': data.get('ToWarehouse') or data.get('Warehouse', ''),
            'sap_from_warehouse': data.get('FromWarehouse', ''),
            'sap_to_warehouse': data.get('ToWarehouse', ''),
            'sap_remarks': data.get('Comments', ''),
            'sap_lines': json.dumps(data.get('DocumentLines', []), indent=2),
            'sap_raw_data': json.dumps(data, indent=2),
            'state': 'new',
            'error_message': False,
        }

    def _prepare_move_lines(self, picking):
        self.ensure_one()
        moves = []
        try:
            sap_lines = json.loads(self.sap_lines or '[]')
        except Exception:
            return moves
        for ln in sap_lines:
            item_code = ln.get('ItemCode', '')
            product = self.env['product.product'].search(
                [('default_code', '=', item_code)], limit=1)
            if not product:
                continue
            move_vals = {
                'name': ln.get('ItemDescription', item_code),
                'product_id': product.id,
                'product_uom_qty': ln.get('Quantity', 1.0) or 1.0,
                'product_uom': product.uom_id.id,
                'picking_id': picking.id,
                'location_id': picking.location_id.id,
                'location_dest_id': picking.location_dest_id.id,
            }
            moves.append((0, 0, move_vals))
        return moves

    def _get_picking_type(self):
        self.ensure_one()
        type_code_map = {
            'receipt': 'incoming',
            'issue': 'outgoing',
            'transfer': 'internal',
            'count': 'internal',
        }
        code = type_code_map.get(self.sap_entry_type, 'incoming')
        return self.env['stock.picking.type'].search([('code', '=', code)], limit=1)

    def _prepare_odoo_vals(self):
        """Map SAP inventory entry to stock.picking vals."""
        self.ensure_one()
        picking_type = self._get_picking_type()
        vals = {
            'picking_type_id': picking_type.id if picking_type else False,
            'location_id': picking_type.default_location_src_id.id if picking_type else False,
            'location_dest_id': picking_type.default_location_dest_id.id if picking_type else False,
            'scheduled_date': self.sap_doc_date,
            'note': self.sap_remarks,
            'origin': self.sap_doc_num,
        }
        return vals

    def _migrate_to_odoo(self):
        self.ensure_one()
        try:
            vals = self._prepare_odoo_vals()
            if self.odoo_picking_id:
                if self.odoo_picking_id.state == 'draft':
                    self.odoo_picking_id.write(vals)
            else:
                picking = self.env['stock.picking'].create(vals)
                self._prepare_move_lines(picking)
                self.odoo_picking_id = picking.id
            self.write({'state': 'done', 'error_message': False,
                        'migration_date': fields.Datetime.now()})
        except Exception as e:
            self.write({'state': 'error', 'error_message': str(e),
                        'migration_date': fields.Datetime.now()})
            _logger.error('Inventory %s migration failed: %s', self.sap_doc_num, e)

    def action_retry(self):
        for rec in self:
            rec._migrate_to_odoo()

    def action_view_picking(self):
        self.ensure_one()
        if not self.odoo_picking_id:
            raise UserError(_('No Odoo transfer linked yet.'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'stock.picking',
            'res_id': self.odoo_picking_id.id,
            'view_mode': 'form',
            'target': 'current',
        }
