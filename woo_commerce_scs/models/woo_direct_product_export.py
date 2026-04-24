# -*- coding: utf-8 -*-
# See LICENSE file for full copyright and licensing details.
"""
WooCommerce Direct Product Export
===================================
This module adds WooCommerce export fields and methods DIRECTLY onto
``product.template`` — no middleware layer (``woo.product.template.ept``)
is used for the export flow.

Fields added to product.template
---------------------------------
* ``woo_product_id``         – WooCommerce product ID (set after first export)
* ``woo_instance_id``        – Which WooCommerce instance this product belongs to
* ``is_exported_to_woo``     – True once successfully exported
* ``woo_export_state``       – draft / success / failed  (for easy filtering)
* ``woo_export_error``       – Last error message (shown in form view)
* ``woo_product_type_direct``– simple / variable (from WooCommerce response)

Export logic
-------------
``export_product_direct_to_woo(instance, force_update, force_image)`` builds
the WooCommerce payload from the native Odoo fields, POSTs or PUTs to the API,
and:
  * On success  → sets ``is_exported_to_woo=True``, ``woo_export_state='success'``
  * On failure  → sets ``is_exported_to_woo=False``, ``woo_export_state='failed'``,
                  stores the error in ``woo_export_error``

Variants are pushed via ``products/{id}/variations`` (simple products get
their stock quantity written inline).

Category is matched via the existing ``woo.product.categ.ept`` records; if
none found, the category slug is sent as a name so WooCommerce creates it.
"""
import logging
import base64
import requests
from odoo import models, fields, api, _
from odoo.exceptions import UserError
from odoo.tools.mimetypes import guess_mimetype

_logger = logging.getLogger("WooCommerce.DirectExport")


class ProductTemplateDirectWoo(models.Model):
    _inherit = 'product.template'

    # ------------------------------------------------------------------
    # WooCommerce direct-export fields
    # ------------------------------------------------------------------

    woo_product_id = fields.Char(
        string='WooCommerce Product ID',
        copy=False,
        readonly=True,
        help="Numeric ID assigned by WooCommerce after the first successful export.",
    )
    woo_instance_id = fields.Many2one(
        'woo.instance.ept',
        string='WooCommerce Instance',
        copy=False,
        ondelete='set null',
        help="The WooCommerce instance this product was exported to.",
    )
    is_exported_to_woo = fields.Boolean(
        string='Exported to WooCommerce',
        copy=False,
        default=False,
        help="Set to True after a successful export to WooCommerce.",
    )
    woo_export_state = fields.Selection(
        selection=[
            ('draft',   'Not Exported'),
            ('success', 'Exported'),
            ('failed',  'Export Failed'),
        ],
        string='WooCommerce Export Status',
        default='draft',
        copy=False,
        help="Tracks the last export attempt result.",
    )
    woo_export_error = fields.Text(
        string='WooCommerce Export Error',
        copy=False,
        readonly=True,
        help="Stores the error message from the last failed export attempt.",
    )
    woo_product_type_direct = fields.Char(
        string='WooCommerce Product Type',
        copy=False,
        readonly=True,
        help="'simple' or 'variable' — set by WooCommerce after export.",
    )
    woo_regular_price = fields.Float(
        string='WooCommerce Regular Price',
        copy=False,
        digits='Product Price',
        help="Regular price returned by WooCommerce after export.",
    )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _woo_get_api(self, instance):
        """Return a live WooCommerce API object for the given instance."""
        return instance.woo_connect()

    def _woo_build_category_payload(self, instance):
        """
        Try to find a matching woo.product.categ.ept record that has already
        been exported.  If not found, return the category name so WooCommerce
        can auto-create it.
        """
        self.ensure_one()
        if not self.categ_id:
            return []

        woo_categ = self.env['woo.product.categ.ept'].search([
            ('woo_instance_id', '=', instance.id),
            ('exported_in_woo', '=', True),
            ('name', '=', self.categ_id.name),
        ], limit=1)

        if woo_categ and woo_categ.woo_categ_id:
            return [{'id': int(woo_categ.woo_categ_id)}]

        # Fall back: pass the name — WooCommerce will create the category
        return [{'name': self.categ_id.name}]

    def _woo_build_attributes_payload(self, instance):
        """
        Build the attributes list for a variable product.
        Tries to use the woo.product.attribute.ept ID when available,
        otherwise sends the name-only form.
        Returns (attributes_list, is_variable).
        """
        self.ensure_one()
        attributes = []
        is_variable = False

        for line in self.attribute_line_ids:
            attr = line.attribute_id
            options = line.value_ids.mapped('name')
            variation = attr.create_variant in ('always', 'dynamic')

            # Try to find exported woo attribute ID
            woo_attr = self.env['woo.product.attribute.ept'].search([
                ('attribute_id', '=', attr.id),
                ('woo_instance_id', '=', instance.id),
                ('exported_in_woo', '=', True),
            ], limit=1)

            attr_data = {
                'name': attr.name,
                'options': options,
                'visible': True,
                'variation': variation,
            }
            if woo_attr and woo_attr.woo_attribute_id:
                attr_data['id'] = int(woo_attr.woo_attribute_id)

            if variation:
                is_variable = True
            attributes.append(attr_data)

        return attributes, is_variable

    def _woo_build_product_payload(self, instance):
        """
        Assemble the full WooCommerce product data dict for this template.
        Returns the dict; raises nothing — caller catches.
        """
        self.ensure_one()

        attributes, is_variable = self._woo_build_attributes_payload(instance)

        data = {
            'name': self.name or '',
            'type': 'variable' if is_variable else 'simple',
            'status': 'publish',
            'description': self.description_sale or self.description or '',
            'regular_price': str(self.list_price),
            'sku': self.default_code or '',
        }

        # Category
        categ_payload = self._woo_build_category_payload(instance)
        if categ_payload:
            data['categories'] = categ_payload

        # Attributes
        if attributes:
            data['attributes'] = attributes

        # Stock for simple products
        if data['type'] == 'simple':
            variant = self.product_variant_ids[:1]
            if variant:
                data['manage_stock'] = True
                data['stock_quantity'] = int(variant.qty_available)

        return data

    def _woo_push_variants(self, wc_api, woo_product_id):
        """
        Create / update variants (product.product) on WooCommerce using
        ``products/{id}/variations``.
        Returns a list of (variant_record, error_msg) tuples.
        errors list is empty when all variants succeeded.
        """
        self.ensure_one()
        errors = []

        if len(self.product_variant_ids) <= 1:
            return errors  # simple product — nothing to do

        for variant in self.product_variant_ids:
            attr_list = []
            for ptav in variant.product_template_attribute_value_ids:
                attr_list.append({
                    'name': ptav.attribute_id.name,
                    'option': ptav.name,
                })

            var_data = {
                'sku': variant.default_code or '',
                'regular_price': str(variant.lst_price),
                'manage_stock': True,
                'stock_quantity': int(variant.qty_available),
            }
            if attr_list:
                var_data['attributes'] = attr_list

            # Decide POST vs PUT
            if variant.woo_variant_woo_id:
                resp = wc_api.put(
                    'products/%s/variations/%s' % (woo_product_id, variant.woo_variant_woo_id),
                    var_data
                )
            else:
                resp = wc_api.post('products/%s/variations' % woo_product_id, var_data)

            if resp.status_code not in (200, 201):
                try:
                    msg = resp.json().get('message', resp.text)
                except Exception:
                    msg = resp.text
                errors.append((variant, msg))
                _logger.warning("Variant export failed for %s: %s", variant.display_name, msg)
            else:
                result = resp.json()
                variant.sudo().write({'woo_variant_woo_id': str(result.get('id', ''))})

        return errors

    # ------------------------------------------------------------------
    # Main export entry point
    # ------------------------------------------------------------------

    def export_product_direct_to_woo(self, instance, force_update=False, force_image=False):
        """
        Export the selected product.template records directly to WooCommerce.

        :param instance:     woo.instance.ept record
        :param force_update: if True, re-export already-exported products
        :param force_image:  if True (and force_update), also push images
        :return: dict  {'success': [names], 'failed': [(name, error)]}
        """
        selected_ids = self.env.context.get('active_ids', [])
        products = self.sudo().search([('id', 'in', selected_ids)]) if selected_ids else self

        if not products:
            raise UserError(_("Please select at least one product to export."))

        try:
            wc_api = self._woo_get_api(instance)
        except Exception as e:
            raise UserError(_("Could not connect to WooCommerce: %s") % str(e))

        success_names = []
        failed_pairs = []   # [(product_name, error_msg)]

        for product in products:
            # Skip already-exported unless force_update requested
            if product.is_exported_to_woo and not force_update:
                _logger.info("Skipping already-exported product: %s", product.name)
                continue

            try:
                payload = product._woo_build_product_payload(instance)
            except Exception as e:
                err = "Failed to build export data: %s" % str(e)
                product.sudo().write({
                    'woo_export_state': 'failed',
                    'woo_export_error': err,
                    'is_exported_to_woo': False,
                })
                failed_pairs.append((product.name, err))
                _logger.error("Payload build error for %s: %s", product.name, err)
                continue

            # ---- POST or PUT ----
            try:
                if product.woo_product_id and product.is_exported_to_woo:
                    # Update existing
                    resp = wc_api.put('products/%s' % product.woo_product_id, payload)
                else:
                    # Create new
                    resp = wc_api.post('products', payload)
            except Exception as e:
                err = "API request failed: %s" % str(e)
                product.sudo().write({
                    'woo_export_state': 'failed',
                    'woo_export_error': err,
                    'is_exported_to_woo': False,
                })
                failed_pairs.append((product.name, err))
                _logger.error("API error for %s: %s", product.name, err)
                continue

            # ---- Handle response ----
            if resp.status_code not in (200, 201):
                try:
                    err_body = resp.json()
                    err = "[%s] %s" % (
                        err_body.get('code', resp.status_code),
                        err_body.get('message', resp.text),
                    )
                except Exception:
                    err = "HTTP %s: %s" % (resp.status_code, resp.text)

                product.sudo().write({
                    'woo_export_state': 'failed',
                    'woo_export_error': err,
                    'is_exported_to_woo': False,
                })
                failed_pairs.append((product.name, err))
                _logger.error("WooCommerce rejected product %s: %s", product.name, err)
                continue

            # ---- Success ----
            try:
                result = resp.json()
            except Exception:
                result = {}

            woo_id = str(result.get('id', ''))
            product.sudo().write({
                'woo_product_id': woo_id,
                'woo_instance_id': instance.id,
                'is_exported_to_woo': True,
                'woo_export_state': 'success',
                'woo_export_error': False,
                'woo_product_type_direct': result.get('type', ''),
                'woo_regular_price': float(result.get('regular_price') or product.list_price),
                'default_code': result.get('sku') or product.default_code or '',
            })

            # Push variants for variable products
            if result.get('type') == 'variable' and woo_id:
                var_errors = product._woo_push_variants(wc_api, woo_id)
                if var_errors:
                    var_err_msgs = "; ".join(
                        "[%s] %s" % (v.display_name, e) for v, e in var_errors
                    )
                    # Product itself succeeded — note variant errors separately
                    product.sudo().write({
                        'woo_export_error': "Variants with errors: " + var_err_msgs,
                    })
                    failed_pairs.append((
                        product.name + " (variant errors)",
                        var_err_msgs
                    ))

            # Push product image if requested
            if force_image and product.image_1920 and woo_id:
                product._woo_push_product_image(wc_api, woo_id, instance)

            success_names.append(product.name)
            _logger.info("Exported product '%s' → WooCommerce ID %s", product.name, woo_id)

        self.env.cr.commit()
        return {'success': success_names, 'failed': failed_pairs}

    def _woo_push_product_image(self, wc_api, woo_product_id, instance):
        """Upload the product's main image to WooCommerce via XMLRPC then link it."""
        self.ensure_one()
        try:
            from ..img_upload import img_file_upload
            mime_type = guess_mimetype(base64.b64decode(self.image_1920))
            res = img_file_upload.upload_image(
                instance, self.image_1920,
                '%s_%s' % (self.name, self.id),
                mime_type
            )
            if res and res.get('url'):
                wc_api.put('products/%s' % woo_product_id, {
                    'images': [{'src': res['url']}]
                })
        except Exception as e:
            _logger.warning("Image upload failed for product %s: %s", self.name, str(e))

    # ------------------------------------------------------------------
    # Smart button / quick actions
    # ------------------------------------------------------------------

    def action_open_in_woocommerce(self):
        """Open the WooCommerce admin product URL in a new tab."""
        self.ensure_one()
        if not self.woo_product_id or not self.woo_instance_id:
            raise UserError(_("This product has not been exported to WooCommerce yet."))
        url = "%s/wp-admin/post.php?post=%s&action=edit" % (
            self.woo_instance_id.woo_host.rstrip('/'),
            self.woo_product_id
        )
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'new'}

    def action_reset_woo_export(self):
        """Reset the export state so this product can be re-exported from scratch."""
        self.ensure_one()
        self.sudo().write({
            'woo_product_id': False,
            'woo_instance_id': False,
            'is_exported_to_woo': False,
            'woo_export_state': 'draft',
            'woo_export_error': False,
            'woo_product_type_direct': False,
        })


class ProductProductDirectWoo(models.Model):
    """Store the WooCommerce variation ID directly on product.product."""
    _inherit = 'product.product'

    woo_variant_woo_id = fields.Char(
        string='WooCommerce Variation ID',
        copy=False,
        readonly=True,
        help="ID of the WooCommerce product variation linked to this Odoo variant.",
    )
