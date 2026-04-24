# -*- coding: utf-8 -*-
# See LICENSE file for full copyright and licensing details.
import ast
import logging
from datetime import datetime, timedelta

import requests

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger("WooCommerce")


class LoyaltyProgram(models.Model):
    _inherit = "loyalty.program"

    woo_instance_id = fields.Many2one("woo.instance.ept", "Instance", copy=False)
    exported_in_woo = fields.Boolean("Exported in WooCommerce", copy=False)
    woo_description = fields.Text("Woo Description")
    woo_free_shipping = fields.Boolean("Allow Free Shipping")
    woo_individual_use = fields.Boolean()
    woo_exclude_sale_items = fields.Boolean()
    woo_email_restrictions = fields.Char()
    woo_maximum_amount = fields.Float("Maximum Spend")
    woo_limit_usage_to_x_items = fields.Integer()
    woo_usage_limit_per_user = fields.Integer()
    woo_usage_count = fields.Integer()
    woo_used_by = fields.Char()
    woo_product_ids = fields.Many2many(
        "woo.product.template.ept", 'woo_loyalty_program_product_tmpl_rel', 'program_id', 'woo_product_id', "Products"
    )
    woo_product_variant_ids = fields.Many2many(
        "woo.product.product.ept", 'woo_loyalty_program_product_variant_rel', 'program_id', 'woo_product_id',
        "Product Variants"
    )
    woo_exclude_product_ids = fields.Many2many(
        "woo.product.template.ept", 'woo_loyalty_program_exclude_product_tmpl_rel', 'program_id', 'woo_product_id',
        "Exclude Products"
    )
    woo_exclude_product_variant_ids = fields.Many2many(
        "woo.product.product.ept", 'woo_loyalty_program_exclude_product_variant_rel', 'program_id', 'woo_product_id',
        "Exclude Product Variants"
    )
    woo_product_category_ids = fields.Many2many(
        'woo.product.categ.ept', 'woo_loyalty_program_categ_rel', 'program_id', 'woo_categ_id', "Product Categories"
    )
    woo_excluded_product_category_ids = fields.Many2many(
        'woo.product.categ.ept', 'woo_loyalty_program_exclude_categ_rel', 'program_id', 'woo_categ_id',
        "Exclude Product Categories"
    )
    woo_coupon_code = fields.Char("Coupon Code", compute="_compute_woo_coupon_code", inverse="_inverse_woo_coupon_code")
    woo_coupon_id = fields.Char("WooCommerce Id", compute="_compute_woo_coupon_meta")

    @api.depends('coupon_ids.code')
    def _compute_woo_coupon_code(self):
        for program in self:
            program.woo_coupon_code = program.coupon_ids[:1].code or False

    def _inverse_woo_coupon_code(self):
        for program in self:
            coupon = program._get_or_create_woo_coupon_card(program.woo_coupon_code)
            if coupon.code != program.woo_coupon_code:
                coupon.code = program.woo_coupon_code

    @api.depends('coupon_ids.woo_coupon_id')
    def _compute_woo_coupon_meta(self):
        for program in self:
            program.woo_coupon_id = program.coupon_ids[:1].woo_coupon_id or False

    def _get_or_create_woo_coupon_card(self, code=False):
        self.ensure_one()
        coupon = self.coupon_ids[:1]
        if coupon:
            return coupon
        return self.env['loyalty.card'].with_context(loyalty_no_mail=True, tracking_disable=True).create({
            'program_id': self.id,
            'code': code or self.name,
            'points': 1,
            'woo_instance_id': self.woo_instance_id.id,
            'exported_in_woo': self.exported_in_woo,
        })

    def _build_product_domain(self, product_ids, exclude_product_ids, category_ids, exclude_category_ids):
        domain = []
        if product_ids:
            domain.append(('id', 'in', product_ids))
        if category_ids:
            domain.append(('categ_id', 'child_of', category_ids))
        if exclude_product_ids:
            domain.append(('id', 'not in', exclude_product_ids))
        if exclude_category_ids:
            domain.append(('categ_id', 'not in', exclude_category_ids))
        return str(domain or [])

    def _prepare_woo_product_mapping(self, coupon, instance):
        tmpl_obj = self.env["woo.product.template.ept"]
        variant_obj = self.env["woo.product.product.ept"]
        categ_obj = self.env["woo.product.categ.ept"]

        include_tmpl = tmpl_obj.search([
            ("woo_tmpl_id", "in", coupon.get("product_ids", [])),
            ("woo_instance_id", "=", instance.id)
        ])
        exclude_tmpl = tmpl_obj.search([
            ("woo_tmpl_id", "in", coupon.get("excluded_product_ids", [])),
            ("woo_instance_id", "=", instance.id)
        ])
        include_variant = variant_obj.search([
            ("variant_id", "in", coupon.get("product_ids", [])),
            ("woo_instance_id", "=", instance.id)
        ])
        exclude_variant = variant_obj.search([
            ("variant_id", "in", coupon.get("excluded_product_ids", [])),
            ("woo_instance_id", "=", instance.id)
        ])
        include_categ = categ_obj.search([
            ("woo_categ_id", "in", coupon.get("product_categories", [])),
            ("woo_instance_id", "=", instance.id)
        ])
        exclude_categ = categ_obj.search([
            ("woo_categ_id", "in", coupon.get("excluded_product_categories", [])),
            ("woo_instance_id", "=", instance.id)
        ])

        include_product_ids = include_tmpl.mapped('product_tmpl_id.product_variant_ids').ids + include_variant.mapped('product_id').ids
        exclude_product_ids = exclude_tmpl.mapped('product_tmpl_id.product_variant_ids').ids + exclude_variant.mapped('product_id').ids
        include_category_ids = include_categ.mapped('product_categ_id').ids
        exclude_category_ids = exclude_categ.mapped('product_categ_id').ids

        return {
            'woo_product_ids': include_tmpl,
            'woo_product_variant_ids': include_variant,
            'woo_exclude_product_ids': exclude_tmpl,
            'woo_exclude_product_variant_ids': exclude_variant,
            'woo_product_category_ids': include_categ,
            'woo_excluded_product_category_ids': exclude_categ,
            'product_domain': self._build_product_domain(
                include_product_ids, exclude_product_ids, include_category_ids, exclude_category_ids
            ),
            'include_product_ids': include_product_ids,
            'include_category_ids': include_category_ids,
        }

    def _prepare_woo_program_vals(self, coupon, instance, mapping):
        usage_limit = int(coupon.get("usage_limit") or 0)
        return {
            'name': coupon.get("code"),
            'program_type': 'coupons',
            'applies_on': 'current',
            'trigger': 'auto',
            'woo_instance_id': instance.id,
            'exported_in_woo': True,
            'active': True,
            'date_to': coupon.get("date_expires") or False,
            'limit_usage': bool(usage_limit),
            'max_usage': usage_limit or 1,
            'woo_description': coupon.get("description"),
            'woo_free_shipping': coupon.get("free_shipping"),
            'woo_individual_use': coupon.get("individual_use"),
            'woo_exclude_sale_items': coupon.get("exclude_sale_items"),
            'woo_email_restrictions': ",".join(coupon.get("email_restrictions", [])) if coupon.get("email_restrictions") else False,
            'woo_maximum_amount': float(coupon.get("maximum_amount", 0.0)),
            'woo_limit_usage_to_x_items': coupon.get("limit_usage_to_x_items"),
            'woo_usage_limit_per_user': coupon.get("usage_limit_per_user"),
            'woo_usage_count': coupon.get("usage_count"),
            'woo_used_by': ",".join(coupon.get("used_by", [])) if isinstance(coupon.get("used_by"), list) else coupon.get("used_by"),
            'woo_product_ids': [(6, 0, mapping['woo_product_ids'].ids)],
            'woo_product_variant_ids': [(6, 0, mapping['woo_product_variant_ids'].ids)],
            'woo_exclude_product_ids': [(6, 0, mapping['woo_exclude_product_ids'].ids)],
            'woo_exclude_product_variant_ids': [(6, 0, mapping['woo_exclude_product_variant_ids'].ids)],
            'woo_product_category_ids': [(6, 0, mapping['woo_product_category_ids'].ids)],
            'woo_excluded_product_category_ids': [(6, 0, mapping['woo_excluded_product_category_ids'].ids)],
        }

    def _prepare_woo_rule_vals(self, coupon, mapping):
        vals = {
            'reward_point_amount': 1,
            'reward_point_mode': 'order',
            'minimum_qty': 0,
            'minimum_amount': float(coupon.get("minimum_amount", 0.0)),
            'minimum_amount_tax_mode': 'incl',
            'product_domain': mapping['product_domain'],
        }
        if len(mapping['include_product_ids']) == 1:
            vals['product_ids'] = [(6, 0, mapping['include_product_ids'])]
        return vals

    def _prepare_woo_reward_vals(self, coupon, mapping):
        discount_type = coupon.get("discount_type")
        product_domain = mapping['product_domain']
        return {
            'reward_type': 'discount',
            'required_points': 1,
            'discount': float(coupon.get("amount") or 0.0),
            'discount_mode': 'percent' if discount_type == 'percent' else 'per_order',
            'discount_applicability': 'specific' if product_domain != '[]' or discount_type == 'fixed_product' else 'order',
            'discount_product_domain': product_domain,
        }

    def _sync_coupon_components(self, coupon_data, queue_line=None, instance=None):
        self.ensure_one()
        mapping = self._prepare_woo_product_mapping(coupon_data, instance or self.woo_instance_id)
        self.write(self._prepare_woo_program_vals(coupon_data, instance or self.woo_instance_id, mapping))

        rule_vals = self._prepare_woo_rule_vals(coupon_data, mapping)
        reward_vals = self._prepare_woo_reward_vals(coupon_data, mapping)

        rule = self.rule_ids[:1]
        if rule:
            rule.write(rule_vals)
        else:
            self.write({'rule_ids': [(0, 0, rule_vals)]})
        reward = self.reward_ids[:1]
        if reward:
            reward.write(reward_vals)
        else:
            self.write({'reward_ids': [(0, 0, reward_vals)]})

        coupon_card = self._get_or_create_woo_coupon_card(coupon_data.get("code"))
        coupon_card.with_context(loyalty_no_mail=True, tracking_disable=True).write({
            'code': coupon_data.get("code"),
            'woo_coupon_id': str(coupon_data.get("id")),
            'woo_instance_id': (instance or self.woo_instance_id).id,
            'exported_in_woo': True,
            'points': 1,
            'expiration_date': coupon_data.get("date_expires") or False,
        })
        if queue_line:
            queue_line.coupon_id = self.id
        return coupon_card

    def create_woo_coupon_log_lines(self, message, instance, queue_line=None, operation_type="import"):
        if queue_line:
            queue_line.state = "failed"
        return self.env["common.log.lines.ept"].create_common_log_line_ept(
            operation_type=operation_type, module="woocommerce_ept", woo_instance_id=instance.id,
            model_name=self._name, message=message,
            woo_coupon_data_queue_line_id=queue_line and queue_line.id
        )

    def check_woocommerce_response(self, response, process, instance):
        common_log_line_obj = self.env["common.log.lines.ept"]
        operation = "import" if process == "Import Coupons" else "export"
        if not isinstance(response, requests.models.Response):
            return common_log_line_obj.create_common_log_line_ept(
                operation_type=operation, module="woocommerce_ept", woo_instance_id=instance.id,
                model_name=self._name, message=process + "Response is not in proper format :: %s" % response
            )
        if response.status_code not in [200, 201]:
            return common_log_line_obj.create_common_log_line_ept(
                operation_type=operation, module="woocommerce_ept", woo_instance_id=instance.id,
                model_name=self._name, message=response.content
            )
        try:
            return response.json()
        except Exception as error:
            return common_log_line_obj.create_common_log_line_ept(
                operation_type=operation, module="woocommerce_ept", woo_instance_id=instance.id,
                model_name=self._name, message="Json Error : While" + process + "\n%s" % error
            )

    def create_or_update_woo_coupon(self, coupon, queue_line, instance):
        code = coupon.get("code")
        coupon_id = str(coupon.get("id"))
        coupon_card = self.env['loyalty.card'].with_context(active_test=False).search([
            '&', ('woo_coupon_id', '=', coupon_id), ('woo_instance_id', '=', instance.id)
        ], limit=1)
        program = coupon_card.program_id if coupon_card else self.with_context(active_test=False).search([
            ('woo_instance_id', '=', instance.id), '|', ('name', '=', code), ('coupon_ids.code', '=', code)
        ], limit=1)
        if not program:
            program = self.create({
                'name': code,
                'program_type': 'coupons',
                'applies_on': 'current',
                'trigger': 'auto',
                'woo_instance_id': instance.id,
                'exported_in_woo': True,
            })
        program._sync_coupon_components(coupon, queue_line=queue_line, instance=instance)
        return program

    def create_or_write_coupon(self, queue_lines):
        instance = queue_lines.instance_id
        programs = self.env['loyalty.program']
        commit_count = 0
        for queue_line in queue_lines:
            commit_count += 1
            if commit_count == 10:
                queue_line.coupon_data_queue_id.is_process_queue = True
                self._cr.commit()
                commit_count = 0
            coupon = ast.literal_eval(queue_line.coupon_data)
            if not coupon.get("code"):
                self.create_woo_coupon_log_lines(
                    "Coupon code not available in coupon number %s" % coupon.get("id"), instance, queue_line
                )
                continue
            program = self.create_or_update_woo_coupon(coupon, queue_line, instance)
            if not program:
                continue
            queue_line.state = "done"
            queue_line.coupon_data = False
            programs += program
            queue_line.coupon_data_queue_id.is_process_queue = False
        return programs

    def woo_import_all_coupons(self, wc_api, page, instance):
        try:
            res = wc_api.get("coupons", params={"per_page": 100, 'page': page})
        except Exception as error:
            raise UserError(_("Something went wrong while importing Coupons.\n\nPlease Check your Connection and Instance Configuration.\n\n" + str(error)))
        result = self.check_woocommerce_response(res, "Import Coupons", instance)
        return result if isinstance(result, list) else False

    def create_woo_coupon_data_queue(self, woo_instance, coupon_data, created_by="import"):
        queue_obj = self.env["woo.coupon.data.queue.ept"]
        vals = {"woo_instance_id": woo_instance.id, "created_by": created_by}
        coupon_queues = []
        while coupon_data:
            data = coupon_data[:100]
            if data:
                coupon_data_queue = queue_obj.create(vals)
                coupon_queues.append(coupon_data_queue.id)
                coupon_data_queue.create_woo_data_queue_lines(data)
                if not coupon_data_queue.coupon_data_queue_line_ids:
                    coupon_data_queue.unlink()
                del coupon_data[:100]
                process_coupon_cron = self.env.ref('woo_commerce_scs.process_woo_coupon_data', raise_if_not_found=False)
                if not process_coupon_cron:
                    raise UserError(_('Core of Process Coupon is deleted, please upgrade Woo Commerce module'))
                if not process_coupon_cron.active:
                    process_coupon_cron.write({'active': True, 'numbercall': 10, 'nextcall': datetime.now() + timedelta(minutes=2)})
        return coupon_queues

    def sync_woo_coupons(self, instance):
        wc_api = instance.woo_connect()
        try:
            res = wc_api.get('coupons', params={"per_page": 100})
        except Exception as error:
            raise UserError(_("Something went wrong while importing Coupons.\n\nPlease Check your Connection and Instance Configuration.\n\n" + str(error)))
        results = self.check_woocommerce_response(res, "Import Coupons", instance)
        if not isinstance(results, list):
            return False
        total_pages = res.headers.get('x-wp-totalpages') or 1
        if int(total_pages) >= 2:
            for page in range(2, int(total_pages) + 1):
                results += self.woo_import_all_coupons(wc_api, page, instance)
        if not results:
            return False
        return self.create_woo_coupon_data_queue(instance, results)

    def get_coupon_product_data(self):
        self.ensure_one()
        product_ids = self.woo_product_ids.mapped('woo_tmpl_id') + self.woo_product_variant_ids.mapped('variant_id')
        exclude_product_ids = self.woo_exclude_product_ids.mapped('woo_tmpl_id') + self.woo_exclude_product_variant_ids.mapped('variant_id')
        return product_ids, exclude_product_ids

    def get_coupon_category_data(self):
        self.ensure_one()
        return self.woo_product_category_ids.mapped('woo_categ_id'), self.woo_excluded_product_category_ids.mapped('woo_categ_id')

    def prepare_vals_to_export_update_coupon(self, coupon, woo_product_tmpl_ids, woo_product_exclude_tmpl_ids,
                                             woo_category_ids, woo_exclude_category_ids):
        self.ensure_one()
        reward = self.reward_ids[:1]
        return {
            'code': coupon.code,
            'description': str(self.woo_description or ''),
            'discount_type': 'percent' if reward.discount_mode == 'percent' else 'fixed_cart',
            'free_shipping': self.woo_free_shipping,
            'amount': str(reward.discount),
            'date_expires': "{}".format(self.date_to or ''),
            'minimum_amount': str(self.rule_ids[:1].minimum_amount or 0.0),
            'maximum_amount': str(self.woo_maximum_amount or 0.0),
            'individual_use': self.woo_individual_use,
            'exclude_sale_items': self.woo_exclude_sale_items,
            'product_ids': woo_product_tmpl_ids,
            'excluded_product_ids': woo_product_exclude_tmpl_ids,
            'product_categories': woo_category_ids,
            'excluded_product_categories': woo_exclude_category_ids,
            'email_restrictions': self.woo_email_restrictions.split(",") if self.woo_email_restrictions else [],
            'usage_limit': self.max_usage if self.limit_usage else 0,
            'limit_usage_to_x_items': self.woo_limit_usage_to_x_items,
            'usage_limit_per_user': self.woo_usage_limit_per_user,
        }

    @api.model
    def export_coupons(self, instance):
        wc_api = instance.woo_connect()
        coupons = []
        _logger.info("Preparing Woo coupon export for instance=%s program_ids=%s", instance.id, self.ids)
        for program in self:
            coupon_cards = program.coupon_ids.filtered(lambda c: not c.exported_in_woo)
            if not coupon_cards:
                coupon_cards = program._get_or_create_woo_coupon_card(program.woo_coupon_code or program.name)
            woo_product_tmpl_ids, woo_product_exclude_tmpl_ids = program.get_coupon_product_data()
            woo_category_ids, woo_exclude_category_ids = program.get_coupon_category_data()
            for coupon in coupon_cards:
                export_vals = program.prepare_vals_to_export_update_coupon(
                    coupon, woo_product_tmpl_ids, woo_product_exclude_tmpl_ids, woo_category_ids,
                    woo_exclude_category_ids
                )
                _logger.info(
                    "Prepared Woo coupon payload for program_id=%s coupon_id=%s code=%s woo_instance_id=%s woo_coupon_id=%s payload=%s",
                    program.id, coupon.id, export_vals.get('code'), program.woo_instance_id.id, coupon.woo_coupon_id, export_vals
                )
                coupons.append(export_vals)
        if not coupons:
            _logger.info("Woo coupon export aborted because prepared payload list is empty.")
            return False
        try:
            _logger.info("Sending %s coupon(s) to WooCommerce instance=%s", len(coupons), instance.id)
            res = wc_api.post("coupons/batch", {"create": coupons})
        except Exception as error:
            raise UserError(_("Something went wrong while Exporting Coupons.\n\nPlease Check your Connection and Instance Configuration.\n\n" + str(error)))
        response = self.check_woocommerce_response(res, "Export Coupons", instance)
        _logger.info("Woo coupon export response for instance=%s: %s", instance.id, response)
        if not isinstance(response, dict):
            return False
        for woo_coupon in response.get("create", []):
            exported_cards = self.mapped('coupon_ids').filtered(
                lambda c: c.code.lower() == woo_coupon.get("code", "").lower() and c.woo_instance_id == instance
            )
            for coupon in exported_cards:
                coupon.write({
                    'woo_coupon_id': str(woo_coupon.get("id")),
                    'woo_instance_id': instance.id,
                    'exported_in_woo': True,
                })
                if coupon.program_id and all(c.exported_in_woo for c in coupon.program_id.coupon_ids):
                    coupon.program_id.write({'exported_in_woo': True})
        return True

    def update_woo_coupons(self, instances):
        for instance in instances:
            wc_api = instance.woo_connect()
            coupons = []
            for program in self:
                woo_product_tmpl_ids, woo_product_exclude_tmpl_ids = program.get_coupon_product_data()
                woo_category_ids, woo_exclude_category_ids = program.get_coupon_category_data()
                vals = program.prepare_vals_to_export_update_coupon(
                    woo_product_tmpl_ids, woo_product_exclude_tmpl_ids, woo_category_ids, woo_exclude_category_ids
                )
                vals.update({'id': program.coupon_ids[:1].woo_coupon_id})
                coupons.append(vals)
            try:
                res = wc_api.put("coupons/batch", {'update': coupons})
            except Exception as error:
                raise UserError(_("Something went wrong while Updating Coupons.\n\nPlease Check your Connection and Instance Configuration.\n\n" + str(error)))
            self.check_woocommerce_response(res, "Update Coupon", instance)
        return True


class LoyaltyCard(models.Model):
    _inherit = "loyalty.card"

    woo_coupon_id = fields.Char("WooCommerce Id", copy=False)
    woo_instance_id = fields.Many2one("woo.instance.ept", "Instance", copy=False)
    exported_in_woo = fields.Boolean("Exported in WooCommerce", copy=False)
