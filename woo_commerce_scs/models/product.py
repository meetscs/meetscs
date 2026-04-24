# -*- coding: utf-8 -*-
# See LICENSE file for full copyright and licensing details.
import json

from odoo import models, fields, api, _
from odoo.exceptions import UserError


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _compute_woo_product_count(self):
        woo_product_obj = self.env['woo.product.product.ept']
        for product in self:
            woo_products = woo_product_obj.sudo().search([('product_id', '=', product.id)])
            product.woo_product_count = len(woo_products) if woo_products else 0

    woo_product_count = fields.Integer(string='# Sales Count', compute='_compute_woo_product_count')
    image_url = fields.Char(size=600, string='Image URL')

    def write(self, vals):
        """
        This method use to archive/active woo product base on odoo product.
        @author: Maulik Barad on Date 21-May-2020.
        Migrated by Maulik Barad on Date 07-Oct-2021.
        """
        if 'active' in vals.keys():
            woo_product_product_obj = self.env['woo.product.product.ept']
            for product in self:
                woo_product = woo_product_product_obj.search([('product_id', '=', product.id)])
                if vals.get('active'):
                    woo_product = woo_product_product_obj.with_context(active_test=False).search(
                        [('product_id', '=', product.id), ('active', '=', False)])
                woo_product.write({'active': vals.get('active')})
        return super(ProductProduct, self).write(vals)


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    @api.depends_context('uid')
    def _compute_woo_sync_fields(self):
        woo_product_template_obj = self.env['woo.product.template.ept'].sudo()
        for template in self:
            woo_templates = woo_product_template_obj.search([('product_tmpl_id', '=', template.id)])
            exported_templates = woo_templates.filtered('exported_in_woo')
            template.woo_template_count = len(woo_templates)
            template.woo_exported_in_woo = bool(exported_templates)
            if exported_templates:
                template.woo_sync_status = 'synced'
            elif woo_templates:
                template.woo_sync_status = 'prepared'
            else:
                template.woo_sync_status = 'not_synced'

    def write(self, vals):
        """
        This method use to archive/unarchive woo product templates base on odoo product templates.
        :parameter: self, vals
        :return: res
        @author: Haresh Mori @Emipro Technologies Pvt. Ltd on date 09/12/2019.
        :Task id: 158502
        Migrated by Maulik Barad on Date 07-Oct-2021.
        """
        if 'active' in vals.keys():
            woo_product_template_obj = self.env['woo.product.template.ept']
            for template in self:
                woo_templates = woo_product_template_obj.search([('product_tmpl_id', '=', template.id)])
                if vals.get('active'):
                    woo_templates = woo_product_template_obj.search([('product_tmpl_id', '=', template.id),
                                                                     ('active', '=', False)])
                woo_templates.write({'active': vals.get('active')})
        res = super(ProductTemplate, self).write(vals)
        return res

    def _get_woo_sync_instance(self):
        instances = self.env['woo.instance.ept'].search([('active', '=', True)])
        if not instances:
            raise UserError(_("No active WooCommerce instance found."))
        if len(instances) > 1:
            raise UserError(_(
                "Multiple active WooCommerce instances were found.\n"
                "Please keep only one active instance for this server action, or use the instance-specific flow."
            ))
        return instances

    def _get_synced_woo_templates(self, instance):
        woo_templates = self.env['woo.product.template.ept'].search([
            ('product_tmpl_id', 'in', self.ids),
            ('woo_instance_id', '=', instance.id),
            ('exported_in_woo', '=', True),
        ])
        if not woo_templates:
            raise UserError(_("No synced WooCommerce products were found for the selected products."))
        return woo_templates

    def action_woo_sync_to_woocommerce(self):
        templates = self.filtered(lambda template: template.detailed_type == 'product')
        if not templates:
            raise UserError(_("Please select at least one storable product."))

        missing_sku_templates = templates.filtered(
            lambda template: any(not variant.default_code for variant in template.product_variant_ids)
        )
        if missing_sku_templates:
            raise UserError(_(
                "All selected product variants must have an Internal Reference (SKU) before WooCommerce sync."
            ))

        instance = self._get_woo_sync_instance()
        queue = self.env['woo.product.data.queue.ept'].create({
            'woo_instance_id': instance.id,
            'created_by': 'import',
        })
        log_line_obj = self.env['common.log.lines.ept']
        prepare_wizard = self.env['woo.prepare.product.for.export.ept'].create({
            'export_method': 'direct',
            'woo_instance_id': instance.id,
        })
        process_wizard = self.env['woo.process.import.export'].create({
            'woo_instance_id': instance.id,
            'woo_is_set_price': True,
            'woo_is_set_image': False,
            'woo_basic_detail': True,
            'woo_publish': 'publish',
        })
        process_wizard.import_export_category_tag(instance)
        for template in templates:
            queue_line = self.env['woo.product.data.queue.line.ept'].create({
                'woo_instance_id': instance.id,
                'synced_date': fields.Datetime.now(),
                'last_process_date': fields.Datetime.now(),
                'queue_id': queue.id,
                'name': template.name,
            })
            try:
                prepare_wizard.export_direct_in_woo(template)
                woo_template = self.env['woo.product.template.ept'].search([
                    ('product_tmpl_id', '=', template.id),
                    ('woo_instance_id', '=', instance.id),
                ], limit=1)
                if not woo_template:
                    raise UserError(_("No WooCommerce layer record was created for %s.") % template.display_name)

                if woo_template.exported_in_woo:
                    queue_line.write({
                        'state': 'done',
                        'woo_synced_data_id': woo_template.woo_tmpl_id,
                        'woo_synced_data': json.dumps({
                            'product_tmpl_id': template.id,
                            'woo_template_id': woo_template.woo_tmpl_id,
                            'status': 'already_synced',
                        }),
                    })
                    log_line_obj.create_common_log_line_ept(
                        operation_type='export',
                        module='woocommerce_ept',
                        woo_instance_id=instance.id,
                        model_name='product.template',
                        res_id=template.id,
                        woo_product_queue_line_id=queue_line.id,
                        message=_("Product was already synced in WooCommerce."),
                        log_line_type='success',
                    )
                    continue

                valid_woo_templates = process_wizard.woo_filter_templates(woo_template)
                if not valid_woo_templates:
                    raise UserError(_("No exportable WooCommerce template found for %s.") % template.display_name)

                self.env['woo.product.template.ept'].export_products_in_woo(
                    instance,
                    valid_woo_templates,
                    process_wizard.woo_is_set_price,
                    process_wizard.woo_publish,
                    process_wizard.woo_is_set_image,
                    process_wizard.woo_basic_detail,
                )
                woo_template.invalidate_recordset(['exported_in_woo', 'woo_tmpl_id'])
                if woo_template.exported_in_woo:
                    queue_line.write({
                        'state': 'done',
                        'woo_synced_data_id': woo_template.woo_tmpl_id,
                        'woo_synced_data': json.dumps({
                            'product_tmpl_id': template.id,
                            'woo_template_id': woo_template.woo_tmpl_id,
                            'status': 'synced',
                        }),
                    })
                    log_line_obj.create_common_log_line_ept(
                        operation_type='export',
                        module='woocommerce_ept',
                        woo_instance_id=instance.id,
                        model_name='product.template',
                        res_id=template.id,
                        woo_product_queue_line_id=queue_line.id,
                        message=_("Product synced successfully to WooCommerce."),
                        log_line_type='success',
                    )
                else:
                    queue_line.write({'state': 'failed'})
                    log_line_obj.create_common_log_line_ept(
                        operation_type='export',
                        module='woocommerce_ept',
                        woo_instance_id=instance.id,
                        model_name='product.template',
                        res_id=template.id,
                        woo_product_queue_line_id=queue_line.id,
                        message=_("WooCommerce sync did not complete successfully."),
                    )
            except Exception as error:
                queue_line.write({'state': 'failed'})
                log_line_obj.create_common_log_line_ept(
                    operation_type='export',
                    module='woocommerce_ept',
                    woo_instance_id=instance.id,
                    model_name='product.template',
                    res_id=template.id,
                    woo_product_queue_line_id=queue_line.id,
                    message=str(error),
                )
                template.message_post(body=_(
                    "WooCommerce sync failed for instance %s.<br/>%s"
                ) % (instance.name, error))
        return True

    def action_woo_update_products(self):
        templates = self.filtered(lambda template: template.detailed_type == 'product')
        if not templates:
            raise UserError(_("Please select at least one storable product."))

        instance = self._get_woo_sync_instance()
        woo_templates = templates._get_synced_woo_templates(instance)
        process_wizard = self.env['woo.process.import.export'].create({
            'woo_instance_id': instance.id,
            'woo_is_set_price': True,
            'woo_is_set_image': False,
            'woo_basic_detail': True,
            'woo_publish': False,
        })
        process_wizard.import_export_category_tag(instance)
        self.env['woo.product.template.ept'].update_products_in_woo(
            instance,
            woo_templates,
            process_wizard.woo_is_set_price,
            process_wizard.woo_publish,
            process_wizard.woo_is_set_image,
            process_wizard.woo_basic_detail,
        )
        for template in templates:
            template.message_post(body=_("WooCommerce product updated for instance %s.") % instance.name)
        return True

    def action_woo_publish_products(self):
        instance = self._get_woo_sync_instance()
        woo_templates = self._get_synced_woo_templates(instance)
        for woo_template in woo_templates:
            woo_template.woo_published()
        for template in woo_templates.mapped('product_tmpl_id'):
            template.message_post(body=_("WooCommerce product published for instance %s.") % instance.name)
        return True

    def action_woo_unpublish_products(self):
        instance = self._get_woo_sync_instance()
        woo_templates = self._get_synced_woo_templates(instance)
        for woo_template in woo_templates:
            woo_template.woo_unpublished()
        for template in woo_templates.mapped('product_tmpl_id'):
            template.message_post(body=_("WooCommerce product unpublished for instance %s.") % instance.name)
        return True

    def action_woo_export_stock(self):
        instance = self._get_woo_sync_instance()
        woo_templates = self._get_synced_woo_templates(instance)
        stock_wizard = self.env['woo.process.import.export'].create({
            'woo_instance_id': instance.id,
            'export_stock_from': fields.Datetime.now(),
        })
        queues = self.env['woo.product.template.ept'].woo_create_queue_for_export_stock(instance, woo_templates)
        if not queues:
            queues = stock_wizard.update_stock_in_woo()
        for template in woo_templates.mapped('product_tmpl_id'):
            template.message_post(body=_("WooCommerce stock export started for instance %s.") % instance.name)
        return True

    woo_template_count = fields.Integer(string='# Sales', compute='_compute_woo_sync_fields')
    woo_exported_in_woo = fields.Boolean(string='Synced to WooCommerce', compute='_compute_woo_sync_fields')
    woo_sync_status = fields.Selection([
        ('not_synced', 'Not Synced'),
        ('prepared', 'Prepared'),
        ('synced', 'Synced'),
    ], string='Woo Sync Status', compute='_compute_woo_sync_fields')


class ProductCategory(models.Model):
    _name = 'product.category'
    _inherit = ['product.category', 'mail.thread', 'mail.activity.mixin']

    def _post_woo_category_message(self, body):
        for category in self:
            if hasattr(category, 'message_post'):
                category.message_post(body=body)

    @api.depends(
        'woo_category_mapping_ids',
        'woo_category_mapping_ids.exported_in_woo',
        'woo_category_mapping_ids.woo_categ_id',
        'woo_category_mapping_ids.name',
    )
    def _compute_woo_category_sync_fields(self):
        for category in self:
            woo_categories = category.woo_category_mapping_ids.sudo()
            exported_categories = woo_categories.filtered('exported_in_woo')
            category.woo_category_mapping_count = len(woo_categories)
            category.woo_category_exported_in_woo = bool(exported_categories)
            category.woo_categ_id_display = ", ".join(
                list(filter(None, exported_categories.mapped('woo_categ_id')))
            )
            if exported_categories:
                category.woo_category_sync_status = 'synced'
            elif woo_categories:
                category.woo_category_sync_status = 'prepared'
            else:
                category.woo_category_sync_status = 'not_synced'

    def _get_woo_sync_instance(self):
        instances = self.env['woo.instance.ept'].search([('active', '=', True)])
        if not instances:
            raise UserError(_("No active WooCommerce instance found."))
        if len(instances) > 1:
            raise UserError(_(
                "Multiple active WooCommerce instances were found.\n"
                "Please keep only one active instance for this server action, or use the instance-specific flow."
            ))
        return instances

    def _get_woo_category_mapping(self, instance):
        self.ensure_one()
        woo_category_obj = self.env['woo.product.categ.ept']
        parent_mapping = self.parent_id and self.parent_id._get_woo_category_mapping(instance) or False
        domain = [('woo_instance_id', '=', instance.id)]
        if parent_mapping:
            domain.append(('parent_id', '=', parent_mapping.id))
        mapping = woo_category_obj.search(
            domain + [('product_categ_id', '=', self.id)],
            limit=1,
        )
        if not mapping:
            fallback_domain = domain + [('name', '=', self.name)]
            mapping = woo_category_obj.search(fallback_domain, limit=1)
            if mapping and not mapping.product_categ_id:
                mapping.product_categ_id = self.id
        if not mapping:
            vals = {
                'name': self.name,
                'product_categ_id': self.id,
                'woo_instance_id': instance.id,
                'parent_id': parent_mapping.id if parent_mapping else False,
                'description': self.woo_description or False,
                'slug': self.woo_slug or False,
                'display': self.woo_display,
                'image': self.woo_image or False,
            }
            mapping = woo_category_obj.create(vals)
        else:
            mapping.write({
                'name': self.name,
                'product_categ_id': self.id,
                'parent_id': parent_mapping.id if parent_mapping else False,
                'description': self.woo_description or False,
                'slug': self.woo_slug or False,
                'display': self.woo_display,
                'image': self.woo_image or False,
            })
        return mapping

    def _get_synced_woo_category_mappings(self, instance):
        mappings = self.env['woo.product.categ.ept'].search([
            ('product_categ_id', 'in', self.ids),
            ('woo_instance_id', '=', instance.id),
            ('exported_in_woo', '=', True),
        ])
        if not mappings:
            raise UserError(_("No synced WooCommerce product categories were found for the selected categories."))
        return mappings

    def action_woo_export_categories(self):
        instance = self._get_woo_sync_instance()
        mappings = self.env['woo.product.categ.ept']
        for category in self:
            mappings |= category._get_woo_category_mapping(instance)
        mappings = mappings.filtered(lambda categ: not categ.exported_in_woo)
        if not mappings:
            raise UserError(_("All selected categories are already synced with WooCommerce."))
        self.env['woo.product.categ.ept'].export_product_categs(instance, mappings)
        self._post_woo_category_message(_("WooCommerce category export completed for instance %s.") % instance.name)
        return True

    def action_woo_update_categories(self):
        instance = self._get_woo_sync_instance()
        mappings = self.env['woo.product.categ.ept']
        for category in self:
            mappings |= category._get_woo_category_mapping(instance)
        mappings = mappings.filtered('exported_in_woo')
        if not mappings:
            raise UserError(_("No synced WooCommerce category mappings were found to update."))
        self.env['woo.product.categ.ept'].update_product_categs_in_woo(instance, mappings)
        self._post_woo_category_message(_("WooCommerce category update completed for instance %s.") % instance.name)
        return True

    woo_display = fields.Selection([
        ('default', 'Default'),
        ('products', 'Products'),
        ('subcategories', 'Sub Categories'),
        ('both', 'Both'),
    ], string='Woo Display', default='default')
    woo_slug = fields.Char(string='Woo Slug')
    woo_description = fields.Char(string='Woo Description', translate=True)
    woo_image = fields.Binary(string='Woo Image')
    woo_category_mapping_ids = fields.One2many(
        'woo.product.categ.ept', 'product_categ_id', string='Woo Category Mappings'
    )
    woo_category_mapping_count = fields.Integer(
        string='Woo Mapping Count', compute='_compute_woo_category_sync_fields', store=True
    )
    woo_category_exported_in_woo = fields.Boolean(
        string='Synced to WooCommerce', compute='_compute_woo_category_sync_fields', store=True
    )
    woo_category_sync_status = fields.Selection([
        ('not_synced', 'Not Synced'),
        ('prepared', 'Prepared'),
        ('synced', 'Synced'),
    ], string='Woo Sync Status', compute='_compute_woo_category_sync_fields', store=True)
    woo_categ_id_display = fields.Char(
        string='Woo Category Id', compute='_compute_woo_category_sync_fields', store=True
    )


class ProductAttribute(models.Model):
    _inherit = 'product.attribute'

    @api.depends(
        'woo_attribute_mapping_ids',
        'woo_attribute_mapping_ids.exported_in_woo',
        'woo_attribute_mapping_ids.woo_attribute_id',
    )
    def _compute_woo_attribute_sync_fields(self):
        for attribute in self:
            woo_attributes = attribute.woo_attribute_mapping_ids.sudo()
            exported_attributes = woo_attributes.filtered('exported_in_woo')
            attribute.woo_attribute_mapping_count = len(woo_attributes)
            attribute.woo_attribute_exported_in_woo = bool(exported_attributes)
            attribute.woo_attribute_id_display = ", ".join(
                list(filter(None, exported_attributes.mapped('woo_attribute_id')))
            )
            if exported_attributes:
                attribute.woo_attribute_sync_status = 'synced'
            elif woo_attributes:
                attribute.woo_attribute_sync_status = 'prepared'
            else:
                attribute.woo_attribute_sync_status = 'not_synced'

    woo_attribute_mapping_ids = fields.One2many(
        'woo.product.attribute.ept', 'attribute_id', string='Woo Attribute Mappings'
    )
    woo_attribute_mapping_count = fields.Integer(
        string='Woo Mapping Count', compute='_compute_woo_attribute_sync_fields', store=True
    )
    woo_attribute_exported_in_woo = fields.Boolean(
        string='Synced to WooCommerce', compute='_compute_woo_attribute_sync_fields', store=True
    )
    woo_attribute_sync_status = fields.Selection([
        ('not_synced', 'Not Synced'),
        ('prepared', 'Prepared'),
        ('synced', 'Synced'),
    ], string='Woo Sync Status', compute='_compute_woo_attribute_sync_fields', store=True)
    woo_attribute_id_display = fields.Char(
        string='Woo Attribute Id', compute='_compute_woo_attribute_sync_fields', store=True
    )


class ProductAttributeValue(models.Model):
    _inherit = 'product.attribute.value'

    @api.depends(
        'woo_attribute_term_mapping_ids',
        'woo_attribute_term_mapping_ids.exported_in_woo',
        'woo_attribute_term_mapping_ids.woo_attribute_term_id',
    )
    def _compute_woo_attribute_term_sync_fields(self):
        for value in self:
            woo_terms = value.woo_attribute_term_mapping_ids.sudo()
            exported_terms = woo_terms.filtered('exported_in_woo')
            value.woo_attribute_term_mapping_count = len(woo_terms)
            value.woo_attribute_term_exported_in_woo = bool(exported_terms)
            value.woo_attribute_term_id_display = ", ".join(
                list(filter(None, exported_terms.mapped('woo_attribute_term_id')))
            )
            if exported_terms:
                value.woo_attribute_term_sync_status = 'synced'
            elif woo_terms:
                value.woo_attribute_term_sync_status = 'prepared'
            else:
                value.woo_attribute_term_sync_status = 'not_synced'

    woo_attribute_term_mapping_ids = fields.One2many(
        'woo.product.attribute.term.ept', 'attribute_value_id', string='Woo Attribute Term Mappings'
    )
    woo_attribute_term_mapping_count = fields.Integer(
        string='Woo Term Mapping Count', compute='_compute_woo_attribute_term_sync_fields', store=True
    )
    woo_attribute_term_exported_in_woo = fields.Boolean(
        string='Synced to WooCommerce', compute='_compute_woo_attribute_term_sync_fields', store=True
    )
    woo_attribute_term_sync_status = fields.Selection([
        ('not_synced', 'Not Synced'),
        ('prepared', 'Prepared'),
        ('synced', 'Synced'),
    ], string='Woo Sync Status', compute='_compute_woo_attribute_term_sync_fields', store=True)
    woo_attribute_term_id_display = fields.Char(
        string='Woo Attribute Term Id', compute='_compute_woo_attribute_term_sync_fields', store=True
    )


class Pricelist(models.Model):
    _inherit = 'product.pricelist'

    def _get_applicable_rules(self, products, date, **kwargs):
        self and self.ensure_one()
        woo_products = self.env['woo.product.product.ept'].search([('product_id', 'in', products.ids)])
        if woo_products:
            return self.env['product.pricelist.item'].with_context(active_test=False).search(
                self._get_rules_domain_woo_ept(products=products, date=date, **kwargs)
            )
        return self.env['product.pricelist.item'].with_context(active_test=False).search(
            self._get_applicable_rules_domain(products=products, date=date, **kwargs)
        )

    def _get_rules_domain_woo_ept(self, products, date, **kwargs):
        self and self.ensure_one()
        if products._name == 'product.template':
            templates_domain = ('product_tmpl_id', 'in', products.ids)
            products_domain = ('product_id.product_tmpl_id', 'in', products.ids)
        else:
            templates_domain = ('product_tmpl_id', 'in', products.product_tmpl_id.ids)
            products_domain = ('product_id', 'in', products.ids)

        return [
            ('pricelist_id', '=', self.id),
            '|', ('categ_id', '=', False), ('categ_id', 'parent_of', products.categ_id.ids),
            '|', ('product_tmpl_id', '=', False), templates_domain,
            '|', ('product_id', '=', False), products_domain
        ]
