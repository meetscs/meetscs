# -*- coding: utf-8 -*-
# See LICENSE file for full copyright and licensing details.
import logging
from datetime import timedelta
from odoo import models, fields, api, _
from odoo.exceptions import UserError

_logger = logging.getLogger("WooCommerce")


def _get_default_instance(env):
    instance = env['woo.instance.ept'].search([('active', '=', True)], limit=1)
    if not instance:
        raise UserError(_("Please create and configure a WooCommerce Instance first."))
    return instance


# ---------------------------------------------------------------------------
# 0. Export Log Line — transient records, one per product per export run
# ---------------------------------------------------------------------------
class WooProductExportLog(models.TransientModel):
    """
    One row per product per export attempt.
    Opened automatically after "Export Products to WooCommerce" so the user can see:
      - Which products are already in WooCommerce (skipped / in_woocommerce=True)
      - Which were exported successfully this run
      - Which failed and why
    """
    _name = 'woo.product.export.log'
    _description = 'WooCommerce Product Export Log'

    product_id = fields.Many2one('product.template', string='Product', readonly=True)
    product_name = fields.Char(string='Product Name', readonly=True)
    woo_instance_id = fields.Many2one('woo.instance.ept', string='Instance', readonly=True)
    in_woocommerce = fields.Boolean(
        string='In WooCommerce?', readonly=True,
        help="True if this product currently has a WooCommerce product ID.",
    )
    woo_product_id = fields.Char(string='WooCommerce ID', readonly=True)
    export_result = fields.Selection(
        selection=[
            ('skipped', 'Skipped (already exported)'),
            ('success', 'Exported Successfully'),
            ('failed',  'Export Failed'),
            ('no_sku',  'Skipped (no SKU / internal ref)'),
        ],
        string='Result', readonly=True,
    )
    error_message = fields.Text(string='Error / Notes', readonly=True)
    woo_product_url = fields.Char(
        string='WooCommerce URL', readonly=True,
        compute='_compute_woo_product_url',
    )

    @api.depends('woo_product_id', 'woo_instance_id')
    def _compute_woo_product_url(self):
        for rec in self:
            if rec.woo_product_id and rec.woo_instance_id and rec.woo_instance_id.woo_host:
                rec.woo_product_url = "%s/wp-admin/post.php?post=%s&action=edit" % (
                    rec.woo_instance_id.woo_host.rstrip('/'),
                    rec.woo_product_id,
                )
            else:
                rec.woo_product_url = False


# ---------------------------------------------------------------------------
# 1. Product Export Wizard  (bound to product.template)
# ---------------------------------------------------------------------------
class WooExportProductWizard(models.TransientModel):
    _name = 'woo.export.product.wizard'
    _description = 'WooCommerce - Direct Product Export'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )
    force_update = fields.Boolean(
        string='Force Update (re-export already exported products)', default=False,
        help="Re-export products already in WooCommerce (updates them in place).",
    )
    force_image = fields.Boolean(
        string='Push Product Image', default=False,
        help="Upload the product main image. Requires WP admin credentials on the instance.",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_export_products(self):
        """
        Export selected product.template records to WooCommerce, then open
        the Export Log tree view with per-product results.
        The 'in_woocommerce' column shows whether each product is currently
        in WooCommerce (regardless of whether it was touched in this run).
        """
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one product to export."))

        instance = self.woo_instance_id
        products = self.env['product.template'].sudo().browse(selected_ids)

        # Run the actual export
        result = self.env['product.template'].with_context(
            active_ids=selected_ids
        ).export_product_direct_to_woo(
            instance,
            force_update=self.force_update,
            force_image=self.force_image,
        )

        success_names = set(result.get('success', []))
        failed_map = {name: err for name, err in result.get('failed', [])}

        log_vals_list = []
        for product in products:
            product.invalidate_recordset()   # pick up writes made during export
            in_woo = bool(product.is_exported_to_woo and product.woo_product_id)
            p_name = product.name or ('Product #%d' % product.id)

            if p_name in success_names:
                result_key = 'success'
                error_msg = False
            elif p_name in failed_map or (p_name + ' (variant errors)') in failed_map:
                result_key = 'failed'
                error_msg = (failed_map.get(p_name)
                             or failed_map.get(p_name + ' (variant errors)', ''))
            elif not product.default_code:
                result_key = 'no_sku'
                error_msg = "Product has no internal reference (SKU). Set one and retry."
            else:
                result_key = 'skipped'
                error_msg = ("Already exported to WooCommerce (ID: %s). "
                             "Enable 'Force Update' to re-push." % (product.woo_product_id or '?'))

            log_vals_list.append({
                'product_id':      product.id,
                'product_name':    p_name,
                'woo_instance_id': instance.id,
                'in_woocommerce':  in_woo,
                'woo_product_id':  product.woo_product_id or False,
                'export_result':   result_key,
                'error_message':   error_msg,
            })

        log_records = self.env['woo.product.export.log'].create(log_vals_list)

        return {
            'type': 'ir.actions.act_window',
            'name': _('WooCommerce Export Log'),
            'res_model': 'woo.product.export.log',
            'view_mode': 'tree,form',
            'views': [
                (self.env.ref('woo_commerce_scs.view_woo_product_export_log_tree').id, 'tree'),
                (self.env.ref('woo_commerce_scs.view_woo_product_export_log_form').id, 'form'),
            ],
            'domain': [('id', 'in', log_records.ids)],
            'target': 'current',
            'context': {'search_default_group_result': 1},
        }


# ---------------------------------------------------------------------------
# 2. Customer Export Wizard  (bound to res.partner)
# ---------------------------------------------------------------------------
class WooExportCustomerWizard(models.TransientModel):
    _name = 'woo.export.customer.wizard'
    _description = 'WooCommerce - Export Customers'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_export_customers(self):
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one customer to export."))
        self.env['res.partner'].with_context(active_ids=selected_ids).woo_export_customers(self.woo_instance_id)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('WooCommerce'), 'message': _('Customer(s) exported successfully.'),
                       'sticky': False, 'type': 'success'},
        }


# ---------------------------------------------------------------------------
# 3. Attribute Export Wizard  (bound to product.attribute)
# ---------------------------------------------------------------------------
class WooExportAttributeWizard(models.TransientModel):
    _name = 'woo.export.attribute.wizard'
    _description = 'WooCommerce - Export Attributes'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_export_attributes(self):
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one attribute to export."))
        attributes = self.env['product.attribute'].browse(selected_ids)
        woo_tmpl_obj = self.env['woo.product.template.ept']
        instance = self.woo_instance_id
        exported_count = sum(
            1 for attr in attributes
            if woo_tmpl_obj.export_product_attributes_in_woo(instance, attr)
        )
        if not exported_count:
            raise UserError(_("No attributes were exported. They may already exist in WooCommerce."))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('WooCommerce'), 'message': _('%d attribute(s) exported.') % exported_count,
                       'sticky': False, 'type': 'success'},
        }


# ---------------------------------------------------------------------------
# 4. Category Export Wizard  (bound to woo.product.categ.ept)
# ---------------------------------------------------------------------------
class WooExportCategoryWizard(models.TransientModel):
    _name = 'woo.export.category.wizard'
    _description = 'WooCommerce - Export Categories'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_export_categories(self):
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one category to export."))
        categ_obj = self.env['woo.product.categ.ept']
        instance = self.woo_instance_id
        woo_categs = categ_obj.search([
            ('id', 'in', selected_ids), ('woo_instance_id', '=', instance.id), ('exported_in_woo', '=', False),
        ])
        if not woo_categs:
            raise UserError(_("No categories to export (already exported or wrong instance)."))
        categ_obj.export_product_categs(instance, woo_categs)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('WooCommerce'), 'message': _('%d categor(y/ies) exported.') % len(woo_categs),
                       'sticky': False, 'type': 'success'},
        }


# ---------------------------------------------------------------------------
# 5. Stock Export Wizard  (bound to product.template)
# ---------------------------------------------------------------------------
class WooExportStockWizard(models.TransientModel):
    _name = 'woo.export.stock.wizard'
    _description = 'WooCommerce - Export Stock'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_export_stock(self):
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one product to export stock."))
        woo_tmpl_obj = self.env['woo.product.template.ept']
        instance = self.woo_instance_id
        woo_templates = woo_tmpl_obj.search([
            ('product_tmpl_id', 'in', selected_ids),
            ('woo_instance_id', '=', instance.id),
        ])
        if not woo_templates:
            raise UserError(_("None of the selected products have been exported to WooCommerce yet for instance '%s'.")
                            % instance.name)
        odoo_products = woo_templates.woo_product_ids.mapped('product_id').ids
        queue_ids = woo_tmpl_obj.with_context(
            updated_products_in_inventory=odoo_products
        ).woo_create_queue_for_export_stock(instance, woo_templates)
        if not queue_ids:
            return {
                'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('WooCommerce'), 'message': _('Stock already up to date.'),
                           'sticky': False, 'type': 'warning'},
            }
        action = self.env.ref("woo_commerce_scs.action_woo_export_stock_queue").sudo().read()[0]
        form_view = self.sudo().env.ref("woo_commerce_scs.woo_export_stock_form_view_ept")
        if len(queue_ids) == 1:
            action.update({"view_id": (form_view.id, form_view.name), "res_id": queue_ids[0],
                           "views": [(form_view.id, "form")]})
        else:
            action["domain"] = [("id", "in", queue_ids)]
        return action


# ---------------------------------------------------------------------------
# 6. Order Status Update Wizard  (bound to sale.order)
# ---------------------------------------------------------------------------
class WooExportOrderStatusWizard(models.TransientModel):
    _name = 'woo.export.order.status.wizard'
    _description = 'WooCommerce - Update Order Status'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_update_order_status(self):
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one sale order to update."))
        orders = self.env['sale.order'].browse(selected_ids)
        woo_orders = orders.filtered(
            lambda order: order.woo_order_id and order.woo_instance_id == self.woo_instance_id
        )
        if not woo_orders:
            raise UserError(_(
                "None of the selected orders are linked to the selected WooCommerce instance."
            ))
        self.env['sale.order'].update_woo_order_status(self.woo_instance_id, sales_orders=woo_orders)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('WooCommerce'), 'message': _('Order status updated successfully.'),
                       'sticky': False, 'type': 'success'},
        }


# ---------------------------------------------------------------------------
# 7. Coupon Export Wizard  (bound to loyalty.program)
# ---------------------------------------------------------------------------
class WooExportCouponWizard(models.TransientModel):
    _name = 'woo.export.coupon.wizard'
    _description = 'WooCommerce - Export Coupons'

    woo_instance_id = fields.Many2one(
        'woo.instance.ept', string='WooCommerce Instance', required=True,
        options="{'no_create': True, 'no_create_edit': True}",
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        instance = _get_default_instance(self.env)
        if instance:
            res['woo_instance_id'] = instance.id
        return res

    def action_export_coupons(self):
        selected_ids = self.env.context.get('active_ids', [])
        if not selected_ids:
            raise UserError(_("Please select at least one coupon to export."))
        coupons_obj = self.env['loyalty.program']
        instance = self.woo_instance_id
        selected_programs = coupons_obj.search([('id', 'in', selected_ids)])
        # Native Odoo generated coupon programs do not carry a Woo instance yet.
        # Bind the selected programs and their generated cards to the chosen instance before export.
        programs_to_bind = selected_programs.filtered(lambda p: not p.woo_instance_id)
        if programs_to_bind:
            programs_to_bind.write({'woo_instance_id': instance.id})
            programs_to_bind.mapped('coupon_ids').write({'woo_instance_id': instance.id})
        woo_coupons = selected_programs.filtered(lambda p: p.woo_instance_id == instance and p.coupon_ids.filtered(
            lambda c: not c.exported_in_woo
        ))
        if not woo_coupons:
            raise UserError(_("No coupons to export (already exported or wrong instance)."))
        woo_coupons.export_coupons(instance)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('WooCommerce'), 'message': _('Coupon export started for %d program(s).') % len(woo_coupons),
                       'sticky': False, 'type': 'success'},
        }
