import logging
import requests
from urllib3.exceptions import InsecureRequestWarning

from odoo import api, fields, models, _
from odoo.exceptions import UserError

requests.packages.urllib3.disable_warnings(InsecureRequestWarning)

_logger = logging.getLogger(__name__)


class SapConfig(models.Model):
    _name = 'sap.config'
    _description = 'SAP Connection Configuration'
    _rec_name = 'name'

    name = fields.Char('Configuration Name', required=True, default='SAP Migration Config')
    sap_base_url = fields.Char(
        'SAP Base URL', required=True,
        help='Base URL of your SAP / ngrok tunnel, e.g. https://your-server.ngrok-free.app',
    )
    sap_username = fields.Char('SAP Username')
    sap_password = fields.Char('SAP Password')
    sap_api_key = fields.Char('Bearer Token / API Key')
    company_id = fields.Many2one('res.company', 'Company', default=lambda self: self.env.company)
    active = fields.Boolean(default=True)
    connection_status = fields.Selection([
        ('not_tested', 'Not Tested'),
        ('success', 'Connected'),
        ('failed', 'Failed'),
    ], string='Connection Status', default='not_tested', readonly=True)

    # ── Endpoint paths ────────────────────────────────────────────────────────
    items_endpoint = fields.Char('Items Endpoint', default='/api/items')
    accounts_endpoint = fields.Char('Accounts Endpoint', default='/api/accounts')
    customers_endpoint = fields.Char('Customers Endpoint', default='/api/customers')
    vendors_endpoint = fields.Char('Vendors Endpoint', default='/api/vendors')
    journals_endpoint = fields.Char('Journals Endpoint', default='/api/journals')
    taxes_endpoint = fields.Char('Taxes Endpoint', default='/api/taxes')

    # ── HTTP helpers ──────────────────────────────────────────────────────────

    def _get_headers(self):
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
        if self.sap_api_key:
            headers['Authorization'] = 'Bearer %s' % self.sap_api_key
        return headers

    def _call_sap_api(self, endpoint, method='GET', payload=None):
        self.ensure_one()
        url = self.sap_base_url.rstrip('/') + '/' + endpoint.lstrip('/')
        auth = (self.sap_username, self.sap_password) if self.sap_username else None
        try:
            response = requests.request(
                method, url,
                headers=self._get_headers(),
                auth=auth,
                json=payload,
                timeout=60,
                verify=False,
            )
            response.raise_for_status()
            return response.json()
        except requests.exceptions.ConnectionError as e:
            raise UserError(_('Connection error: %s') % str(e))
        except requests.exceptions.Timeout:
            raise UserError(_('Request timed out. Check that the SAP server is reachable.'))
        except requests.exceptions.HTTPError:
            raise UserError(_('HTTP %s from SAP: %s') % (response.status_code, response.text[:500]))
        except Exception as e:
            raise UserError(_('SAP API call failed: %s') % str(e))

    @staticmethod
    def _extract_list(data):
        """SAP responses may wrap records in 'items', 'value', or be a bare list."""
        if isinstance(data, list):
            return data
        for key in ('items', 'value', 'data'):
            if isinstance(data.get(key), list):
                return data[key]
        return []

    # ── Connection test ───────────────────────────────────────────────────────

    def action_test_connection(self):
        self.ensure_one()
        try:
            self._call_sap_api(self.items_endpoint)
            self.connection_status = 'success'
            return self._notify(_('Connection Successful'),
                                _('Connected to SAP at %s') % self.sap_base_url,
                                'success')
        except Exception as e:
            self.connection_status = 'failed'
            raise UserError(str(e))

    # ── Master data fetch actions ─────────────────────────────────────────────

    def action_fetch_items(self):
        self.ensure_one()
        data = self._call_sap_api(self.items_endpoint)
        result = self.env['sap.migration.item'].process_sap_data(self._extract_list(data))
        return self._migration_result('Items', result, 'sap.migration.item')

    def action_fetch_accounts(self):
        self.ensure_one()
        data = self._call_sap_api(self.accounts_endpoint)
        result = self.env['sap.migration.account'].process_sap_data(self._extract_list(data))
        return self._migration_result('Accounts', result, 'sap.migration.account')

    def action_fetch_customers(self):
        self.ensure_one()
        data = self._call_sap_api(self.customers_endpoint)
        result = self.env['sap.migration.partner'].process_sap_data(
            self._extract_list(data), partner_type='customer')
        return self._migration_result('Customers', result, 'sap.migration.partner')

    def action_fetch_vendors(self):
        self.ensure_one()
        data = self._call_sap_api(self.vendors_endpoint)
        result = self.env['sap.migration.partner'].process_sap_data(
            self._extract_list(data), partner_type='vendor')
        return self._migration_result('Vendors', result, 'sap.migration.partner')

    def action_fetch_journals(self):
        self.ensure_one()
        data = self._call_sap_api(self.journals_endpoint)
        result = self.env['sap.migration.journal'].process_sap_data(self._extract_list(data))
        return self._migration_result('Journals', result, 'sap.migration.journal')

    def action_fetch_taxes(self):
        self.ensure_one()
        data = self._call_sap_api(self.taxes_endpoint)
        result = self.env['sap.migration.tax'].process_sap_data(self._extract_list(data))
        return self._migration_result('Taxes', result, 'sap.migration.tax')

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _notify(title, message, msg_type='success', sticky=False):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': title,
                'message': message,
                'type': msg_type,
                'sticky': sticky,
            },
        }

    def _migration_result(self, label, result, model_name):
        created = result.get('created', 0)
        updated = result.get('updated', 0)
        errors = result.get('errors', 0)
        skipped = result.get('skipped', 0)
        msg = _('%s migration done — %d created, %d updated, %d skipped, %d errors.') % (
            label, created, updated, skipped, errors)
        msg_type = 'success' if errors == 0 else 'warning'
        return {
            'type': 'ir.actions.act_window',
            'name': _('%s Migration Log') % label,
            'res_model': model_name,
            'view_mode': 'list,form',
            'target': 'current',
            'context': {'search_default_state_error': errors > 0},
        }
