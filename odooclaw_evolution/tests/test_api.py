import json

from odoo.tests.common import HttpSavepointCase

TOKEN = 'records-api-test-token'
EMAIL = 'records.api.probe@example.com'
NAME = 'Records API Probe'


class TestOdooClawRecordsApi(HttpSavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.config_parameter'].sudo().set_param(
            'odooclaw_evolution.api_token', TOKEN
        )
        cls.partner = cls.env['res.partner'].create({
            'name': NAME,
            'email': EMAIL,
        })

    def _records(self, payload, token=TOKEN):
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['X-OdooClaw-Token'] = token
        body = json.dumps({'jsonrpc': '2.0', 'params': payload})
        return self.url_open(
            '/odooclaw_evolution/api/records', data=body, headers=headers
        )

    def _result(self, payload):
        response = self._records(payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['result']

    def test_count_counts_the_matching_partners(self):
        result = self._result({
            'action': 'count',
            'model': 'res.partner',
            'domain': [['email', '=', EMAIL]],
        })

        self.assertEqual(result['count'], 1)

    def test_search_returns_the_rows_and_the_total(self):
        result = self._result({
            'action': 'search',
            'model': 'res.partner',
            'domain': [['email', '=', EMAIL]],
            'fields': ['id', 'name', 'email'],
            'limit': 1,
        })

        self.assertEqual(result['count'], 1)
        self.assertEqual(len(result['records']), 1)
        row = result['records'][0]
        self.assertEqual(row['id'], self.partner.id)
        self.assertEqual(row['name'], NAME)
        self.assertEqual(row['email'], EMAIL)

    def test_search_honours_the_limit(self):
        result = self._result({
            'action': 'search',
            'model': 'res.partner',
            'domain': [],
            'fields': ['id'],
            'limit': 2,
        })

        self.assertLessEqual(len(result['records']), 2)
        self.assertGreaterEqual(result['count'], len(result['records']))

    def test_unknown_model_is_a_400(self):
        response = self._records({
            'action': 'count',
            'model': 'nope.nope',
            'domain': [],
        })

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertEqual(payload['error'], 'model_not_found')
        self.assertEqual(payload['model'], 'nope.nope')

    def test_malformed_domain_is_a_400(self):
        response = self._records({
            'action': 'count',
            'model': 'res.partner',
            'domain': 'name = probe',
        })

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_domain')

    def test_unknown_field_in_domain_is_a_400(self):
        response = self._records({
            'action': 'count',
            'model': 'res.partner',
            'domain': [['x_no_such_field', '=', 'probe']],
        })

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['error'], 'invalid_domain')

    def test_missing_token_is_a_401(self):
        response = self._records({
            'action': 'count',
            'model': 'res.partner',
            'domain': [],
        }, token='')

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error'], 'unauthorized')

    def test_wrong_token_is_a_401(self):
        response = self._records({
            'action': 'count',
            'model': 'res.partner',
            'domain': [],
        }, token='not-the-token')

        self.assertEqual(response.status_code, 401)
