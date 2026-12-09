import hashlib
import json
import logging

from lxml import etree

from odoo import http
from odoo.http import request

from odoo.addons.odooclaw_evolution.models.change import invalid_domain

_logger = logging.getLogger(__name__)

CONTEXT_TAGS = ('field', 'group', 'page', 'button', 'notebook')

RECORDS_DEFAULT_LIMIT = 100
RECORDS_MAX_LIMIT = 1000
# The domain rules live in the model (shared with the module proof probe);
# the endpoint delegates to the same helper so both answers stay identical.


class OdooClawEvolutionApi(http.Controller):

    def _check_token(self):
        token = request.httprequest.headers.get('X-OdooClaw-Token')
        expected = request.env['ir.config_parameter'].sudo().get_param(
            'odooclaw_evolution.api_token'
        )
        if not expected or not token or token != expected:
            return False
        return True

    def _api_user(self):
        uid = int(request.env['ir.config_parameter'].sudo().get_param(
            'odooclaw_evolution.api_user_id'
        ) or 2)
        return request.env(user=uid)

    @http.route(
        '/odooclaw_evolution/api/context',
        type='json',
        auth='none',
        csrf=False,
        methods=['POST'],
    )
    def context(self, model=None, view_type='form', view_id=None, res_id=None,
                action_id=None, **kwargs):
        if not self._check_token():
            return {'error': 'unauthorized'}
        if not model:
            return {'error': 'model_required'}
        env = self._api_user()
        if model not in env:
            return {
                'error': 'model_not_found',
                'message': 'Unknown model %r. Use the technical model name, e.g. crm.lead.' % model,
            }
        record = env[model]
        record.check_access_rights('read')
        record.check_access_rule('read')
        options = {'toolbar': False, 'load_filters': False}
        if action_id:
            options['action_id'] = int(action_id)
        if res_id:
            options['res_id'] = int(res_id)
        views = [(int(view_id) if view_id else False, view_type)]
        result = record.get_views(views, options=options)
        view = (result.get('views') or {}).get(view_type) or {}
        model_info = (result.get('models') or {}).get(model) or {}
        arch = view.get('arch') or ''
        fields = view.get('fields') or model_info.get('fields') or {}
        points = []
        if arch:
            try:
                root = etree.fromstring(arch)
                for node in root.iter():
                    name = node.get('name')
                    if not name or node.tag not in CONTEXT_TAGS:
                        continue
                    points.append({
                        'tag': node.tag,
                        'name': name,
                        'string': node.get('string') or '',
                        'xpath': root.getroottree().getpath(node),
                    })
            except Exception:
                _logger.exception('OdooClaw context arch parse failed')
        resolved_view_id = view.get('id') or (int(view_id) if view_id else False)
        view_xmlid = ''
        if resolved_view_id:
            view_record = env['ir.ui.view'].browse(resolved_view_id)
            view_xmlid = view_record.get_external_id().get(resolved_view_id) or ''
        return {
            'model': model,
            'view_type': view_type,
            'view_id': resolved_view_id,
            'view_xmlid': view_xmlid,
            'arch': arch,
            'fields': fields,
            'insert_points': points,
            'models': result.get('models') or {},
        }

    @http.route(
        '/odooclaw_evolution/api/fields',
        type='json',
        auth='none',
        csrf=False,
        methods=['POST'],
    )
    def fields(self, model=None, filter=None, limit=200, **kwargs):
        if not self._check_token():
            return {'error': 'unauthorized'}
        if not model:
            return {'error': 'model_required'}
        env = self._api_user()
        if model not in env:
            return {'error': 'model_not_found'}
        record = env[model]
        record.check_access_rights('read')
        record.check_access_rule('read')
        needle = (filter or '').strip().lower()
        result = {}
        for name, info in record.fields_get().items():
            label = info.get('string') or ''
            if needle and needle not in name.lower() and needle not in label.lower():
                continue
            result[name] = {
                'type': info.get('type') or '',
                'string': label,
                'required': bool(info.get('required')),
                'readonly': bool(info.get('readonly')),
            }
            if len(result) >= max(1, int(limit or 200)):
                break
        return {'model': model, 'fields': result, 'count': len(result)}

    # The engine speaks JSON-RPC: it posts {"jsonrpc": "2.0", "params": {...}}
    # and reads the answer from result. The answer is routed as plain HTTP so a
    # failure can carry its status code (401 without token, 400 for a bad model
    # or domain) instead of a 200 envelope the caller cannot tell apart.
    @http.route(
        '/odooclaw_evolution/api/records',
        type='http',
        auth='none',
        csrf=False,
        methods=['POST'],
    )
    def records(self, **kwargs):
        if not self._check_token():
            return request.make_json_response({'error': 'unauthorized'}, status=401)
        params = self._records_params(kwargs)
        model = params.get('model')
        if not isinstance(model, str) or not model:
            return request.make_json_response({'error': 'model_required'}, status=400)
        action = params.get('action') or 'search'
        if action not in ('search', 'count'):
            return request.make_json_response(
                {'error': 'unknown_action', 'action': action}, status=400
            )
        env = self._api_user()
        if model not in env:
            return request.make_json_response(
                {'error': 'model_not_found', 'model': model}, status=400
            )
        record = env[model].sudo()
        domain = params.get('domain')
        if domain is None:
            domain = []
        invalid = self._invalid_domain(domain)
        if invalid:
            return request.make_json_response(
                {'error': 'invalid_domain', 'message': invalid, 'domain': domain},
                status=400,
            )
        fields = params.get('fields') or []
        if not isinstance(fields, list) or any(
            not isinstance(name, str) for name in fields
        ):
            return request.make_json_response(
                {'error': 'invalid_fields', 'message': 'fields must be a list of names'},
                status=400,
            )
        unknown = [name for name in fields if name not in record._fields]
        if unknown:
            return request.make_json_response(
                {'error': 'invalid_fields', 'fields': unknown}, status=400
            )
        try:
            total = record.search_count(domain)
        except Exception as error:  # noqa: BLE001 - the caller needs the reason
            _logger.info('OdooClaw records count failed: %s', error)
            return request.make_json_response(
                {'error': 'invalid_domain', 'message': str(error), 'domain': domain},
                status=400,
            )
        if action == 'count':
            return request.make_json_response({'jsonrpc': '2.0', 'result': {'count': total}})
        try:
            rows = record.search_read(
                domain,
                fields or None,
                limit=self._records_limit(params),
            )
        except Exception as error:  # noqa: BLE001 - the caller needs the reason
            _logger.info('OdooClaw records search failed: %s', error)
            return request.make_json_response(
                {'error': 'search_failed', 'message': str(error)}, status=400
            )
        return request.make_json_response({
            'jsonrpc': '2.0',
            'result': {'model': model, 'records': rows, 'count': total},
        })

    def _records_params(self, fallback):
        """Read the call parameters, under params and flat alike."""
        body = request.httprequest.get_json(silent=True)
        if isinstance(body, dict):
            nested = body.get('params')
            if isinstance(nested, dict):
                return nested
            return body
        return dict(fallback)

    def _records_limit(self, params):
        try:
            limit = int(params.get('limit') or RECORDS_DEFAULT_LIMIT)
        except (TypeError, ValueError):
            limit = RECORDS_DEFAULT_LIMIT
        return max(1, min(limit, RECORDS_MAX_LIMIT))

    def _invalid_domain(self, domain):
        """Return why a domain cannot reach the ORM, or an empty string."""
        return invalid_domain(domain)

    def _failure_block(self, change, error):
        """Structured registry failure for the gateway, or None.

        The gateway memorizes these so the next attempt of the same module is
        refused before reaching Odoo. Ordinary errors keep travelling as the
        plain message they always did.
        """
        module = change.target_module or ''
        if change.kind == 'module':
            try:
                module = json.loads(change.payload or '{}').get('module') or module
            except ValueError:
                pass
        return change._registry_failure(module, str(error))

    @http.route(
        '/odooclaw_evolution/api/change',
        type='json',
        auth='none',
        csrf=False,
        methods=['POST'],
    )
    def change(self, action=None, **kwargs):
        if not self._check_token():
            return {'error': 'unauthorized'}
        Change = request.env['odooclaw.change'].sudo()
        if action == 'propose':
            payload = kwargs.get('payload') or {}
            # Models like to wrap the payload under its kind
            # ({"view": {...}}). Accept it, store the canonical flat shape.
            if isinstance(payload, dict) and len(payload) == 1:
                key = next(iter(payload))
                if key in ('field', 'view', 'action', 'menu', 'module') and isinstance(payload[key], dict):
                    payload = payload[key]
            stored_payload = json.dumps(payload)
            signature = hashlib.sha256(stored_payload.encode()).hexdigest()
            existing = Change.search([
                ('artifact_hash', '=', signature),
                ('kind', '=', kwargs.get('kind') or 'field'),
                ('level', '=', kwargs.get('level') or 'n1'),
                ('target_model', '=', kwargs.get('target_model') or ''),
                ('target_module', '=', kwargs.get('target_module') or ''),
                ('status', 'in', ('draft', 'validated')),
            ], limit=1, order='id desc')
            if existing:
                # The model often proposes the same change twice while it
                # iterates: reuse the open change instead of piling up rows.
                if existing.status == 'draft':
                    try:
                        existing.action_validate()
                    except Exception as error:  # noqa: BLE001
                        return {
                            'id': existing.id,
                            'reference': existing.reference,
                            'status': existing.status,
                            'validation_error': 'invalid_payload',
                            'message': str(error),
                            'reused': True,
                        }
                return {
                    'id': existing.id,
                    'reference': existing.reference,
                    'status': existing.status,
                    'reused': True,
                }
            change = Change.create({
                'name': kwargs.get('name') or 'API change',
                'request_text': kwargs.get('request_text') or '',
                'kind': kwargs.get('kind') or 'field',
                'level': kwargs.get('level') or 'n1',
                'target_model': kwargs.get('target_model') or '',
                'target_module': kwargs.get('target_module') or '',
                'payload': stored_payload,
            })
            try:
                change.action_validate()
            except Exception as error:  # noqa: BLE001
                return {
                    'id': change.id,
                    'reference': change.reference,
                    'status': change.status,
                    'validation_error': 'invalid_payload',
                    'message': str(error),
                }
            return {'id': change.id, 'reference': change.reference, 'status': change.status}
        change = Change.browse(int(kwargs.get('change_id') or 0)).exists()
        if not change:
            return {'error': 'not_found'}
        if action == 'apply':
            try:
                if change.status == 'draft':
                    change.action_validate()
                change.action_apply()
            except Exception as error:  # noqa: BLE001 - the model must see why
                return {
                    'id': change.id,
                    'reference': change.reference,
                    'status': change.status,
                    'apply_error': 'apply_failed',
                    'message': str(error),
                    'failure': self._failure_block(change, error),
                }
            return {
                'id': change.id,
                'status': change.status,
                'proof': self._json_or_empty(change.proof),
            }
        if action == 'rollback':
            try:
                change.action_rollback()
            except Exception as error:  # noqa: BLE001 - the model must see why
                return {
                    'id': change.id,
                    'reference': change.reference,
                    'status': change.status,
                    'apply_error': 'rollback_failed',
                    'message': str(error),
                }
            return {'id': change.id, 'status': change.status}
        if action == 'detail':
            return {
                'id': change.id,
                'reference': change.reference,
                'status': change.status,
                'kind': change.kind,
                'level': change.level,
                'target_model': change.target_model or '',
                'request_text': change.request_text or '',
                'payload': change.payload or '',
                'snapshot': change.snapshot or '',
                'proof': self._json_or_empty(change.proof),
                'batch_id': change.batch_id.id or None,
                'batch_reference': change.batch_id.reference or '',
                'note': change.note or '',
                'applied_at': str(change.applied_at or ''),
                'rolled_back_at': str(change.rolled_back_at or ''),
            }
        if action == 'status':
            return {'id': change.id, 'reference': change.reference, 'status': change.status}
        return {'error': 'unknown_action'}

    @staticmethod
    def _json_or_empty(text):
        try:
            return json.loads(text or '{}')
        except ValueError:
            return {}

    @http.route(
        '/odooclaw_evolution/api/batch',
        type='json',
        auth='none',
        csrf=False,
        methods=['POST'],
    )
    def batch(self, action=None, **kwargs):
        if not self._check_token():
            return {'error': 'unauthorized'}
        Batch = request.env['odooclaw.batch'].sudo()
        Change = request.env['odooclaw.change'].sudo()
        if action == 'create':
            raw_ids = kwargs.get('change_ids') or []
            if not isinstance(raw_ids, list) or not raw_ids:
                return {'error': 'invalid_batch', 'message': 'change_ids must be a non-empty list'}
            try:
                ids = [int(item) for item in raw_ids]
            except (TypeError, ValueError):
                return {'error': 'invalid_batch', 'message': 'change_ids must be ids'}
            changes = Change.browse(ids).exists()
            if len(changes) != len(set(ids)):
                return {'error': 'invalid_batch', 'message': 'some changes do not exist'}
            batch = Batch.create({
                'name': kwargs.get('name') or 'API batch',
                'session_key': kwargs.get('session_key') or '',
            })
            try:
                batch.link_changes(changes)
            except Exception as error:  # noqa: BLE001 - the caller needs the reason
                batch.unlink()
                return {'error': 'invalid_batch', 'message': str(error)}
            return self._batch_summary(batch)
        # A non-numeric batch_id is a client error, not a server crash: the
        # int() used to raise ValueError and Odoo answered a 500. The route is
        # a JSON-RPC endpoint (every answer travels in the result envelope at
        # HTTP 200), so the error is reported the way every other error of
        # this controller is: a structured result the gateway surfaces.
        try:
            batch_id = int(kwargs.get('batch_id') or 0)
        except (TypeError, ValueError):
            return {'error': 'invalid_batch', 'message': 'batch_id must be an integer'}
        batch = Batch.browse(batch_id).exists()
        if not batch:
            return {'error': 'not_found'}
        if action == 'apply':
            try:
                batch.action_apply()
            except Exception as error:  # noqa: BLE001 - the model must see why
                failed = batch.change_ids.filtered(lambda c: c.status == 'failed')
                failure = self._failure_block(failed[:1], error) if failed else None
                return {
                    'id': batch.id,
                    'reference': batch.reference,
                    'status': batch.status,
                    'apply_error': 'batch_failed',
                    'failed_change': {
                        'id': failed.id,
                        'reference': failed.reference,
                        'kind': failed.kind,
                    } if failed else None,
                    'message': str(error),
                    'failure': failure,
                    'changes': self._batch_changes(batch),
                }
            result = self._batch_summary(batch)
            result['proof'] = self._json_or_empty(batch.proof)
            return result
        if action == 'rollback':
            try:
                batch.action_rollback()
            except Exception as error:  # noqa: BLE001 - the model must see why
                return {
                    'id': batch.id,
                    'reference': batch.reference,
                    'status': batch.status,
                    'apply_error': 'rollback_failed',
                    'message': str(error),
                }
            return self._batch_summary(batch)
        if action == 'detail':
            result = self._batch_summary(batch)
            result['note'] = batch.note or ''
            result['applied_at'] = str(batch.applied_at or '')
            result['rolled_back_at'] = str(batch.rolled_back_at or '')
            result['proof'] = self._json_or_empty(batch.proof)
            return result
        if action == 'discard':
            try:
                batch.action_discard()
            except Exception as error:  # noqa: BLE001 - the model must see why
                return {
                    'id': batch.id,
                    'reference': batch.reference,
                    'status': batch.status,
                    'apply_error': 'discard_failed',
                    'message': str(error),
                }
            return self._batch_summary(batch)
        return {'error': 'unknown_action'}

    def _batch_summary(self, batch):
        return {
            'id': batch.id,
            'reference': batch.reference,
            'status': batch.status,
            'session_key': batch.session_key or '',
            'changes': self._batch_changes(batch),
        }

    def _batch_changes(self, batch):
        return [{
            'id': change.id,
            'reference': change.reference,
            'kind': change.kind,
            'status': change.status,
            'proof': self._json_or_empty(change.proof),
        } for change in batch.change_ids.sorted('batch_sequence')]

    @http.route(
        '/odooclaw_evolution/api/overlay/run',
        type='json',
        auth='none',
        csrf=False,
        methods=['POST'],
    )
    def overlay_run(self, overlay=None, model=None, ids=None, params=None, shadow=False, **kwargs):
        if not self._check_token():
            return {'error': 'unauthorized'}
        Overlay = request.env['odooclaw.overlay'].sudo()
        overlay_record = Overlay.search([('code', '=', overlay)], limit=1)
        if not overlay_record:
            return {'error': 'overlay_not_found'}
        env = request.env(user=overlay_record.user_id.id)
        run = env['odooclaw.overlay.run'].create({
            'overlay_id': overlay_record.id,
            'model': model,
            'res_ids': ','.join(str(item) for item in (ids or [])),
            'params': json.dumps(params or {}),
            'shadow': bool(shadow),
        })
        try:
            run.action_run()
        except Exception as exc:
            current = Overlay.browse(overlay_record.id)
            return {
                'error': str(exc),
                'mode': current.mode,
                'failure_count': current.failure_count,
            }
        current = Overlay.browse(overlay_record.id)
        return {
            'overlay': current.code,
            'mode': current.mode,
            'failure_count': current.failure_count,
        }
