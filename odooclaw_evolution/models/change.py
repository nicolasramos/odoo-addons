import ast
import difflib
import pprint
import hashlib
import json

from lxml import etree
import logging
import os
import re
import shutil
import subprocess
import tempfile

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

LEVELS = [
    ('n0', 'N0 · Data'),
    ('n1', 'N1 · Metadata'),
    ('n2', 'N2 · New module'),
    ('n3', 'N3 · Existing module'),
]

KINDS = [
    ('field', 'Field'),
    ('view', 'View'),
    ('action', 'Server action'),
    ('menu', 'Menu'),
    ('module', 'Python module'),
]

STATUSES = [
    ('draft', 'Draft'),
    ('validated', 'Validated'),
    ('applied', 'Applied'),
    ('rolled_back', 'Rolled back'),
    ('failed', 'Failed'),
]

ALLOWED_FIELD_TYPES = (
    'char', 'text', 'integer', 'float', 'boolean', 'date', 'datetime',
    'selection',
)

FORBIDDEN_CODE_TOKENS = (
    'sudo(', '__import__', 'open(', 'eval(', 'exec(', 'compile(',
)

ALLOWED_MODULE_IMPORTS = {
    'odoo', 'datetime', 'decimal', 'logging', 'json', 'math', 're',
    'collections', 'itertools', 'functools', 'uuid', 'hashlib', 'base64',
    'zoneinfo', 'dateutil', 'pytz',
}
FORBIDDEN_MODULE_NAMES = {
    'eval', 'exec', 'compile', 'open', '__import__', 'globals', 'locals',
    'vars', '__builtins__', 'input', 'breakpoint', 'getattr', 'setattr',
    'delattr',
}
MAX_MODULE_BYTES = 200_000
MODULE_NAME_RE = re.compile(r'^oc_[a-z0-9_]{2,40}$')
MODULE_FILE_RE = re.compile(r'^[A-Za-z0-9_./-]+$')

DOMAIN_OPERATORS = frozenset((
    '=', '!=', '>', '>=', '<', '<=', '=?', 'in', 'not in', 'like', 'not like',
    '=like', '=ilike', 'ilike', 'not ilike', 'child_of', 'parent_of',
))
DOMAIN_PREFIXES = ('&', '|', '!')

# Markers that say the failure is a registry/parse failure of a module, not a
# payload the ledger rejected. The gateway memorizes these to skip the retry.
REGISTRY_FAILURE_MARKERS = (
    'while parsing', 'Invalid model', 'External ID not found',
    'ParseError', 'is not installed', 'Parse error',
)
PARSE_FILE_RE = re.compile(r'while parsing (?P<file>[^\s:]+):(?P<line>\d+)')
PARSE_MODEL_RE = re.compile(r'model="([^"]+)"')
PARSE_REF_RE = re.compile(r'ref="([a-z0-9_]+\.[\w.]+)"')


def invalid_domain(domain):
    """Return why a domain cannot reach the ORM, or an empty string.

    Shared by the records endpoint and the module proof probe: a domain that
    would explode inside search_count is refused before it gets there.
    """
    if not isinstance(domain, list):
        return 'a domain must be a list of terms'
    for term in domain:
        if isinstance(term, str) and term in DOMAIN_PREFIXES:
            continue
        if not isinstance(term, (list, tuple)) or len(term) not in (2, 3):
            return 'every term must be ["<field>", "<operator>", <value>]'
        name, operator = term[0], term[1]
        if not isinstance(name, str) or not name:
            return 'every term needs a field name'
        if operator not in DOMAIN_OPERATORS:
            return 'unknown operator %r' % (operator,)
    return ''

# Field constructors the generated code can use. Every one must carry a help
# text: the rule is the same as for N1 fields, enforced here by reading the AST.
FIELD_CONSTRUCTORS = {
    'Char', 'Text', 'Html', 'Integer', 'Float', 'Monetary', 'Boolean', 'Date',
    'Datetime', 'Selection', 'Many2one', 'One2many', 'Many2many', 'Binary',
    'Json', 'Reference', 'Image',
}


class OdooClawChange(models.Model):
    _name = 'odooclaw.change'
    _description = 'OdooClaw change ledger'
    _order = 'id desc'

    name = fields.Char(required=True)
    reference = fields.Char(readonly=True, copy=False, default='/')
    request_text = fields.Text()
    level = fields.Selection(LEVELS, required=True, default='n1')
    kind = fields.Selection(KINDS, required=True)
    status = fields.Selection(STATUSES, required=True, default='draft')
    target_model = fields.Char()
    target_module = fields.Char(
        help='Module being modified by an N3 change; must be installed.',
    )
    payload = fields.Text()
    snapshot = fields.Text()
    artifact_hash = fields.Char(readonly=True)
    requested_by = fields.Many2one('res.users', default=lambda self: self.env.user, readonly=True)
    approved_by = fields.Many2one('res.users', readonly=True)
    applied_at = fields.Datetime(readonly=True)
    repo_commit = fields.Char(
        readonly=True,
        help='Commit in the bot repository holding the generated module, when a repository is configured.',
    )
    rolled_back_at = fields.Datetime(readonly=True)
    note = fields.Text()
    active = fields.Boolean(default=True)
    batch_id = fields.Many2one(
        'odooclaw.batch', string='Batch', ondelete='set null', readonly=True,
        help='Batch this change was applied with, if any. Deleting the batch '
             'leaves the change free and auditable.',
    )
    batch_sequence = fields.Integer(
        readonly=True, help='Application order inside the batch.',
    )
    proof = fields.Text(
        readonly=True,
        help='JSON proof of what the apply verified: the artifact, its ids '
             'and, for modules, the version and the probed rows. Written by '
             'the ledger alone; a proof sent in a payload is ignored.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('reference', '/') == '/':
                vals['reference'] = self.env['ir.sequence'].next_by_code('odooclaw.change') or '/'
            if vals.get('payload'):
                vals['artifact_hash'] = hashlib.sha256(vals['payload'].encode()).hexdigest()
        return super().create(vals_list)

    def write(self, vals):
        if 'payload' in vals and vals['payload']:
            vals['artifact_hash'] = hashlib.sha256(vals['payload'].encode()).hexdigest()
        return super().write(vals)

    def _parse_payload(self):
        self.ensure_one()
        try:
            payload = json.loads(self.payload or '{}')
        except ValueError as exc:
            raise ValidationError(_('Invalid payload JSON: %s', exc))
        if not isinstance(payload, dict):
            raise ValidationError(_('Payload must be a JSON object.'))
        return payload

    def action_validate(self):
        for change in self:
            payload = change._parse_payload()
            change._validate_payload(payload)
            vals = {
                'status': 'validated',
                'approved_by': self.env.user.id,
            }
            if change.kind == 'module':
                normalized = change._ensure_module_acl(payload)
                if normalized is not payload:
                    vals['payload'] = json.dumps(
                        normalized, ensure_ascii=False, sort_keys=True
                    )
            change.write(vals)
        return True

    def _validate_level(self):
        """The level must match the kind: N1 metadata only, N2 a new module,
        N3 an installed module whose behaviour is changed."""
        if self.kind == 'module':
            if self.level in ('n0', 'n1'):
                raise ValidationError(
                    _('N1 is metadata only. A module change must be N2 (new module) or N3 (existing module).')
                )
            if self.level == 'n2' and (self.target_module or '').strip():
                raise ValidationError(
                    _('N2 creates a new module; leave target_module empty.')
                )
            if self.level == 'n3':
                target = (self.target_module or '').strip()
                if not target:
                    raise ValidationError(
                        _('N3 requires target_module: the installed module whose logic is changed.')
                    )
                if not self.env['ir.module.module'].search_count(
                    [('name', '=', target), ('state', '=', 'installed')]
                ):
                    raise ValidationError(_('Target module %s is not installed.', target))
        else:
            if self.level in ('n2', 'n3'):
                raise ValidationError(
                    _('N2 and N3 are for module changes only. Use N1 for field, view, action or menu changes.')
                )

    def _validate_payload(self, payload):
        self.ensure_one()
        self._validate_level()
        if self.kind == 'field':
            self._validate_field(payload)
        elif self.kind == 'view':
            self._validate_view(payload)
        elif self.kind == 'action':
            self._validate_action(payload)
        elif self.kind == 'menu':
            self._validate_menu(payload)
        elif self.kind == 'module':
            self._validate_module(payload)
        else:
            raise ValidationError(_('Unsupported change kind: %s', self.kind))

    def _validate_field(self, payload):
        items = payload.get('field')
        if isinstance(items, dict):
            self._validate_single_field(items)
            return
        if isinstance(items, list):
            if not items:
                raise ValidationError(_('Field payload requires at least one field.'))
            for item in items:
                self._validate_single_field(item)
            return
        self._validate_single_field(payload)

    def _require_field_help(self):
        """Whether a created field must explain itself (on by default)."""
        value = self.env['ir.config_parameter'].sudo().get_param(
            'odooclaw.require_field_help', 'True'
        )
        return str(value).lower() not in ('false', '0', '')

    def _validate_single_field(self, payload):
        model = payload.get('model')
        name = payload.get('name')
        ttype = payload.get('ttype')
        if not model or not name or not ttype:
            raise ValidationError(_('Field payload requires model, name and ttype.'))
        help_text = (payload.get('help') or '').strip()
        if self._require_field_help() and not help_text:
            raise ValidationError(_(
                'Field %(model)s.%(name)s needs a help text: whoever uses it '
                'has to know what it is for. Add it, or turn off '
                '"Require help on created fields" in the OdooClaw settings.',
                model=model, name=name,
            ))
        payload['help'] = help_text
        if not name.startswith('x_'):
            name = 'x_' + name
            payload['name'] = name
        if ttype not in ALLOWED_FIELD_TYPES:
            raise ValidationError(_('Field type %s is not allowed for N1 changes.', ttype))
        if ttype == 'selection':
            values = payload.get('selection') or []
            if not isinstance(values, list) or not values:
                raise ValidationError(_('Selection fields require a non-empty selection list.'))
            for item in values:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    raise ValidationError(_('Each selection value must be a [value, label] pair.'))
        if model not in self.env:
            raise ValidationError(_('Unknown model: %s', model))
        existing = self.env['ir.model.fields'].sudo().search([
            ('model', '=', model),
            ('name', '=', name),
        ], limit=1)
        if existing:
            raise ValidationError(_('Field %(model)s.%(name)s already exists.', model=model, name=name))

    def _validate_view(self, payload):
        if not payload.get('model') or not payload.get('arch'):
            raise ValidationError(_('View payload requires model and arch.'))
        if '<data' not in payload['arch']:
            raise ValidationError(_('Inherited view arch must be a <data> element.'))
        try:
            etree.fromstring(payload['arch'])
        except Exception as error:  # noqa: BLE001
            raise ValidationError(_('The view arch is not valid XML: %s', error))
        if payload.get('inherit_xmlid') and not self.env.ref(payload['inherit_xmlid'], raise_if_not_found=False):
            raise ValidationError(_('Unknown view xmlid: %s', payload['inherit_xmlid']))

    def _validate_action(self, payload):
        if not payload.get('model') or not payload.get('code'):
            raise ValidationError(_('Action payload requires model and code.'))
        if payload['model'] not in self.env:
            raise ValidationError(_('Unknown model: %s', payload['model']))
        code = payload['code']
        for token in FORBIDDEN_CODE_TOKENS:
            if token in code:
                raise ValidationError(_('Action code contains a forbidden token: %s', token))

    def _validate_menu(self, payload):
        if not payload.get('name'):
            raise ValidationError(_('Menu payload requires name.'))
        for key in ('parent_xmlid', 'action_xmlid'):
            if payload.get(key) and not self.env.ref(payload[key], raise_if_not_found=False):
                raise ValidationError(_('Unknown xmlid in %(key)s: %(value)s', key=key, value=payload[key]))


    def _module_new_models(self, files):
        """Models the module actually creates, so their access rules are not forgotten.

        A class with ``_inherit`` only extends an existing model and inherits its
        ACL. A class with ``_name`` has its own table and starts with no access at
        all: a model nobody can read is dead on arrival, so the generator grants
        internal users the four operations unless the module ships its own CSV.
        """
        names = []
        for rel, content in (files or {}).items():
            if not rel.startswith('models/') or not rel.endswith('.py'):
                continue
            try:
                tree = ast.parse(content)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                declared = None
                inherits = []
                for stmt in node.body:
                    if not (
                        isinstance(stmt, ast.Assign)
                        and len(stmt.targets) == 1
                        and isinstance(stmt.targets[0], ast.Name)
                    ):
                        continue
                    key = stmt.targets[0].id
                    value = stmt.value
                    if key == '_name' and isinstance(value, ast.Constant) and isinstance(value.value, str):
                        declared = value.value
                    elif key == '_inherit':
                        if isinstance(value, ast.Constant) and isinstance(value.value, str):
                            inherits.append(value.value)
                        elif isinstance(value, (ast.List, ast.Tuple)):
                            inherits.extend(
                                el.value
                                for el in value.elts
                                if isinstance(el, ast.Constant) and isinstance(el.value, str)
                            )
                if declared and declared not in inherits and declared not in names:
                    names.append(declared)
        return names

    def _acl_csv(self, models):
        rows = ['id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink']
        for model in sorted(models):
            key = model.replace('.', '_')
            rows.append(
                'access_%s_user,access %s user,model_%s,base.group_user,1,1,1,1'
                % (key, model, key)
            )
        return '\n'.join(rows) + '\n'

    def _ensure_module_acl(self, payload):
        files = payload.get('files') or {}
        acl_rel = 'security/ir.model.access.csv'
        models = self._module_new_models(files)
        if not models or acl_rel in files:
            return payload
        files = dict(files)
        files[acl_rel] = self._acl_csv(models)
        try:
            manifest = ast.literal_eval(files['__manifest__.py'])
        except (ValueError, SyntaxError):
            return payload
        data = list(manifest.get('data') or [])
        if acl_rel not in data:
            data.append(acl_rel)
        manifest['data'] = data
        files['__manifest__.py'] = pprint.pformat(manifest, width=100, sort_dicts=False) + '\n'
        payload = dict(payload)
        payload['files'] = files
        return payload

    def _validate_module(self, payload):
        module = (payload.get('module') or '').strip()
        if not MODULE_NAME_RE.match(module):
            raise ValidationError(_('Module name must match oc_<slug>.'))
        files = payload.get('files')
        if not isinstance(files, dict) or not files:
            raise ValidationError(_('Module payload requires a files object.'))
        for name in ('__manifest__.py', '__init__.py'):
            if name not in files:
                raise ValidationError(_('Module is missing %s.', name))
        total = 0
        for rel, content in files.items():
            if (
                not isinstance(rel, str)
                or not MODULE_FILE_RE.match(rel)
                or '..' in rel
                or rel.startswith('/')
            ):
                raise ValidationError(_('Invalid module file path: %s', rel))
            if not isinstance(content, str):
                raise ValidationError(_('File %s must be text.', rel))
            total += len(content)
            if rel.endswith('.py'):
                self._validate_module_python(rel, content)
        if total > MAX_MODULE_BYTES:
            raise ValidationError(_('Module exceeds the %s byte limit.', MAX_MODULE_BYTES))
        try:
            manifest = ast.literal_eval(files['__manifest__.py'])
        except (ValueError, SyntaxError):
            raise ValidationError(_('Manifest must be a Python literal dict.'))
        if not isinstance(manifest, dict):
            raise ValidationError(_('Manifest must be a dict.'))
        version = str(manifest.get('version') or '')
        if not version.startswith('18.0.'):
            raise ValidationError(_('Manifest version must start with 18.0.'))
        if not manifest.get('installable', True):
            raise ValidationError(_('Module must be installable.'))
        depends = manifest.get('depends') or []
        if not isinstance(depends, list):
            raise ValidationError(_('Manifest depends must be a list.'))
        for dep in depends:
            if not isinstance(dep, str) or not self.env['ir.module.module'].search_count(
                [('name', '=', dep), ('state', '=', 'installed')]
            ):
                raise ValidationError(_('Dependency %s is not installed.', dep))
        if self.level == 'n3':
            target = (self.target_module or '').strip()
            if target and target not in depends:
                raise ValidationError(
                    _('The N3 module must declare %s in its depends.', target)
                )

    def _validate_module_python(self, rel, content):
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            raise ValidationError(
                _('Syntax error in %(file)s: %(err)s', file=rel, err=exc)
            )
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split('.')[0]
                    if root not in ALLOWED_MODULE_IMPORTS:
                        raise ValidationError(
                            _('Import not allowed in %(file)s: %(mod)s', file=rel, mod=alias.name)
                        )
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                root = (node.module or '').split('.')[0]
                if root not in ALLOWED_MODULE_IMPORTS:
                    raise ValidationError(
                        _('Import not allowed in %(file)s: %(mod)s', file=rel, mod=node.module)
                    )
            elif isinstance(node, ast.Attribute):
                if node.attr == 'sudo':
                    raise ValidationError(_('sudo() is not allowed in generated code.'))
            elif isinstance(node, ast.Name):
                if node.id in FORBIDDEN_MODULE_NAMES:
                    raise ValidationError(
                        _('Name %(name)s is not allowed in generated code (%(file)s).', name=node.id, file=rel)
                    )
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in FORBIDDEN_MODULE_NAMES:
                    raise ValidationError(
                        _('Call to %(name)s is not allowed in generated code (%(file)s).', name=func.id, file=rel)
                    )
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == 'fields'
                    and func.attr in FIELD_CONSTRUCTORS
                    and not any(kw.arg == 'help' for kw in node.keywords)
                ):
                    raise ValidationError(_(
                        'Field %(field)s in %(file)s needs a help text: whoever '
                        'uses it has to know what it is for.',
                        field=func.attr, file=rel,
                    ))

    # Snapshot kinds whose artifact is a database record, with the model that
    # holds it. An applied change is only as true as the record it points at.
    ARTIFACT_MODELS = {
        'field': 'ir.model.fields',
        'view': 'ir.ui.view',
        'action': 'ir.actions.server',
        'menu': 'ir.ui.menu',
    }

    def _missing_artifacts(self, payload=None):
        """What the ledger promised that the instance no longer has.

        The status of a change is not evidence: a record or a directory can be
        removed outside the ledger, and then answering "already applied" is a
        lie. The apply path asks this before trusting the status.
        """
        self.ensure_one()
        snapshot = {}
        try:
            snapshot = json.loads(self.snapshot or '{}')
        except ValueError:
            snapshot = {}
        payload = payload or {}
        kind = snapshot.get('kind') or self.kind
        if kind == 'module':
            return self._missing_module_artifact(snapshot, payload)
        if kind == 'fields':
            missing = []
            for item in snapshot.get('fields') or []:
                if not self.env['ir.model.fields'].sudo().browse(
                    item.get('field_id') or 0
                ).exists():
                    missing.append('field %s' % (item.get('field_id') or '?'))
            return missing
        model_name = self.ARTIFACT_MODELS.get(kind)
        if not model_name:
            return []
        record_id = snapshot.get('field_id' if kind == 'field' else '%s_id' % kind)
        record = self.env[model_name].sudo().browse(record_id or 0).exists()
        if record:
            return []
        return ['%s %s' % (model_name, record_id or '?')]

    def _missing_module_artifact(self, snapshot, payload):
        """A module is real when its directory is on disk and Odoo has it
        installed: either half alone survives a redeploy of the other."""
        self.ensure_one()
        missing = []
        module_name = snapshot.get('module') or payload.get('module') or ''
        if not module_name:
            return ['module name not recorded']
        directory = snapshot.get('path') or ''
        if not directory or not os.path.isdir(directory):
            missing.append('directory %s' % (directory or module_name))
        module = self.env['ir.module.module'].sudo().search(
            [('name', '=', module_name)], limit=1
        )
        if not module or module.state != 'installed':
            missing.append('module %s is not installed' % module_name)
        return missing

    def action_apply(self):
        for change in self:
            # A change that belongs to a batch is applied by the batch, as
            # one unit: applying it alone would leave the batch lying about
            # its own state and its proof. The batch itself applies its
            # members through the internal context.
            if change.batch_id and not self.env.context.get('skip_batch_guard'):
                raise UserError(_(
                    'Change %(reference)s belongs to batch %(batch)s: apply '
                    'the batch as a whole, not the change alone.',
                    reference=change.reference, batch=change.batch_id.reference,
                ))
            reapplied = False
            missing = []
            if change.status not in ('applied', 'validated'):
                raise UserError(_('Only validated changes can be applied.'))
            payload = change._parse_payload()
            if change.status == 'applied':
                # Verify before believing: a change applied once whose artifact
                # was deleted afterwards must not keep answering "applied".
                missing = change._missing_artifacts(payload)
                if not missing:
                    continue
                if not payload:
                    error = _(
                        'Artifact missing: %(missing)s. Change %(reference)s is '
                        'marked applied, the artifact is gone and no payload is '
                        'stored to apply it again.',
                        missing='; '.join(missing), reference=change.reference,
                    )
                    change._mark_apply_failed(error)
                    raise UserError(error)
                _logger.warning(
                    'odooclaw: reapplying change %s, artifact missing: %s',
                    change.reference, '; '.join(missing),
                )
                reapplied = True
            created_views = []
            try:
                # A field payload is refused by validation as soon as one of
                # its fields exists, which is what a partial reapply looks
                # like; the apply path itself skips the fields that survived.
                if change.kind != 'field' or not reapplied:
                    change._validate_payload(payload)
                snapshot = change._apply_payload(payload, created_views)
                vals = {
                    'status': 'applied',
                    'applied_at': fields.Datetime.now(),
                }
                if reapplied:
                    vals['note'] = _(
                        'Reapplied: the previous artifact was missing (%s).',
                        '; '.join(missing),
                    )
                if change.kind == 'module':
                    # The generated module lives on the container filesystem, which
                    # a fresh deploy replaces. When a bot repository is configured,
                    # the module goes there too: same record, durable copy.
                    commit = change._push_module_to_repo(
                        snapshot.get('module'), snapshot.get('path')
                    )
                    if commit:
                        snapshot['repo_commit'] = commit
                        vals['repo_commit'] = commit
                vals['snapshot'] = json.dumps(snapshot, default=str)
                vals['proof'] = json.dumps(
                    change._build_proof(snapshot, payload), default=str
                )
                change.write(vals)
            except Exception as error:
                # An apply is all or nothing: a view created before the failure
                # would stay in the database as an orphan and keep breaking the
                # model it was never meant to touch.
                change._discard_created_views(created_views)
                change._mark_apply_failed(error)
                raise
        return True

    def _discard_created_views(self, view_ids):
        """Remove the views an apply created before it failed."""
        self.ensure_one()
        ids = [view_id for view_id in view_ids or [] if view_id]
        if not ids:
            return
        views = self.env['ir.ui.view'].sudo().browse(ids).exists()
        if not views:
            return
        try:
            with self.env.cr.savepoint():
                views.unlink()
        except Exception:  # noqa: BLE001 - cleanup must not hide the real error
            _logger.exception('odooclaw: could not remove the views of a failed apply')
            return
        self.env['ir.ui.view'].flush_model()
        self.env.registry.clear_cache()

    def _mark_apply_failed(self, error):
        """Leave the change saying why it failed, so the ledger tells the truth."""
        self.ensure_one()
        message = str(error) or error.__class__.__name__
        try:
            with self.env.cr.savepoint():
                self.write({'status': 'failed', 'note': message})
        except Exception:  # noqa: BLE001 - recording why must not mask why
            _logger.exception(
                'odooclaw: could not record the apply failure of change %s', self.id
            )

    def _build_proof(self, snapshot, payload):
        """What the apply verified, as a JSON-ready dict.

        The proof is evidence, not a gate: it records the artifact the ledger
        just created (ids, names, version) and, for a module, the rows its
        declared probe finds. The client never sends a proof; the ledger
        computes it from what it actually did.
        """
        self.ensure_one()
        kind = snapshot.get('kind') or self.kind
        if kind == 'field':
            return {
                'kind': 'field',
                'model': payload.get('model') or self.target_model or '',
                'field': payload.get('name') or '',
                'ttype': payload.get('ttype') or '',
                'field_id': snapshot.get('field_id') or None,
                'view_id': snapshot.get('view_id') or None,
                'view_created': bool(snapshot.get('view_id')),
            }
        if kind == 'fields':
            return {
                'kind': 'fields',
                'fields': [
                    {
                        'model': item.get('model') or '',
                        'field': item.get('name') or '',
                        'field_id': item.get('field_id') or None,
                    }
                    for item in snapshot.get('fields') or []
                ],
            }
        if kind == 'view':
            view = self.env['ir.ui.view'].sudo().browse(
                snapshot.get('view_id') or 0
            ).exists()
            inherited_from = ''
            if payload.get('inherit_xmlid'):
                inherited_from = payload['inherit_xmlid']
            elif view and view.inherit_id:
                inherited_from = view.inherit_id.get_external_id().get(
                    view.inherit_id.id
                ) or 'id:%s' % view.inherit_id.id
            return {
                'kind': 'view',
                'model': payload.get('model') or (view.model if view else '') or '',
                'view_type': view.type if view else '',
                'view_id': snapshot.get('view_id') or None,
                'name': payload.get('name') or (view.name if view else '') or '',
                'inherited_from': inherited_from,
            }
        if kind == 'action':
            action = self.env['ir.actions.server'].sudo().browse(
                snapshot.get('action_id') or 0
            ).exists()
            return {
                'kind': 'action',
                'action_id': snapshot.get('action_id') or None,
                'name': payload.get('name') or (action.name if action else '') or '',
                'model': payload.get('model') or (action.model_name if action else '') or '',
            }
        if kind == 'menu':
            menu = self.env['ir.ui.menu'].sudo().browse(
                snapshot.get('menu_id') or 0
            ).exists()
            return {
                'kind': 'menu',
                'menu_id': snapshot.get('menu_id') or None,
                'name': payload.get('name') or (menu.name if menu else '') or '',
                'parent': menu.parent_id.complete_name if menu and menu.parent_id else '',
            }
        if kind == 'module':
            proof = {
                'kind': 'module',
                'module': snapshot.get('module') or payload.get('module') or '',
                'version': snapshot.get('version') or '',
                'state': snapshot.get('state') or '',
                'path': snapshot.get('path') or '',
                'files_changed': snapshot.get('files_changed') or [],
            }
            rows, probe_error = self._probe_rows(payload.get('probe'))
            proof['rows'] = rows
            if probe_error:
                proof['probe_error'] = probe_error
            return proof
        return {'kind': kind}

    def _probe_rows(self, probe):
        """Count the rows a module's declared probe finds, after the install.

        The probe is declarative ({"model": ..., "domain": [...]}) so the
        ledger counts against the ORM itself instead of trusting a number the
        client carries. A broken probe is recorded as probe_error and never
        takes the apply down: the proof is evidence, not a door.
        """
        self.ensure_one()
        if not isinstance(probe, dict):
            return [], ''
        model_name = probe.get('model')
        domain = probe.get('domain') or []
        if not isinstance(model_name, str) or model_name not in self.env:
            return [], 'probe model is not a valid model'
        reason = invalid_domain(domain)
        if reason:
            return [], 'invalid probe domain: %s' % reason
        try:
            count = self.env[model_name].sudo().search_count(domain)
        except Exception as error:  # noqa: BLE001 - a probe must not break the apply
            _logger.info('odooclaw: module probe failed: %s', error)
            return [], str(error)
        return [{'model': model_name, 'count': count}], ''

    @staticmethod
    def _registry_failure(module_name, message):
        """Structure a registry/parse failure so the session can memorize it.

        The real case this serves: a generated module whose ACL XML fails to
        parse (``while parsing .../security/oc_acl.xml:3 ... model="ir.model.access"``).
        Returns None when the message is not a registry failure, so ordinary
        validation errors keep travelling as plain text.
        """
        text = str(message or '')
        if not any(marker in text for marker in REGISTRY_FAILURE_MARKERS):
            return None
        failure = {
            'module': module_name or '',
            'model': '',
            'dependency': '',
            'file': '',
            'line': 0,
            'message': text,
        }
        location = PARSE_FILE_RE.search(text)
        if location:
            failure['file'] = location.group('file')
            failure['line'] = int(location.group('line'))
        model_match = PARSE_MODEL_RE.search(text)
        if model_match:
            failure['model'] = model_match.group(1)
        ref_match = PARSE_REF_RE.search(text)
        if ref_match:
            failure['dependency'] = ref_match.group(1)
        else:
            missing = re.search(r"module (\S+) is not installed", text)
            if missing:
                failure['dependency'] = missing.group(1)
        return failure

    def _repo_settings(self):
        icp = self.env['ir.config_parameter'].sudo()
        return {
            'url': (icp.get_param('odooclaw.repo.url') or '').strip(),
            'token': (icp.get_param('odooclaw.repo.token') or '').strip(),
            'branch': (icp.get_param('odooclaw.repo.branch') or '').strip() or 'main',
            'author': (icp.get_param('odooclaw.repo.author') or '').strip()
            or 'OdooClaw <bot@example.com>',
        }

    @staticmethod
    def _repo_auth_url(url, token):
        """Put the token in the URL when it is https and looks like GitHub."""
        if not token or not url.startswith('https://'):
            return url
        scheme, rest = url.split('://', 1)
        return '%s://x-access-token:%s@%s' % (scheme, token, rest)

    def _push_module_to_repo(self, module_name, module_path):
        """Commit the generated module to the bot's own repository.

        Returns the commit hash, or an empty string when no repository is
        configured (the default: nothing leaves the instance) or when it is
        misconfigured. A failed push never breaks the change: the module is
        installed either way, and the failure is logged with its reason.
        """
        self.ensure_one()
        settings = self._repo_settings()
        if not settings['url']:
            return ''
        if not module_name or not module_path or not os.path.isdir(module_path):
            _logger.warning('odooclaw: cannot push module without a path: %s', module_name)
            return ''
        if not os.path.isabs(module_path):
            module_path = os.path.abspath(module_path)
        workdir = tempfile.mkdtemp(prefix='oc_repo_')
        try:
            auth_url = self._repo_auth_url(settings['url'], settings['token'])
            clone = subprocess.run(
                ['git', 'clone', '--depth', '1', auth_url, workdir],
                capture_output=True, text=True, timeout=120,
            )
            if clone.returncode != 0:
                _logger.warning('odooclaw: repo clone failed: %s', clone.stderr.strip())
                return ''
            branch = settings['branch']
            subprocess.run(
                ['git', '-C', workdir, 'checkout', '-B', branch],
                capture_output=True, text=True, timeout=60,
            )
            target = os.path.join(workdir, module_name)
            if os.path.isdir(target):
                shutil.rmtree(target)
            shutil.copytree(module_path, target)
            name, email = self._parse_author(settings['author'])
            env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
            subprocess.run(
                ['git', '-C', workdir, 'add', module_name],
                capture_output=True, text=True, timeout=60, env=env,
            )
            commit = subprocess.run(
                [
                    'git', '-C', workdir,
                    '-c', 'user.name=%s' % name,
                    '-c', 'user.email=%s' % email,
                    'commit', '-m', '%s %s' % (self.reference or 'EVO', module_name),
                ],
                capture_output=True, text=True, timeout=60, env=env,
            )
            if commit.returncode != 0:
                _logger.warning(
                    'odooclaw: repo commit failed: %s', commit.stderr.strip() or commit.stdout.strip()
                )
                return ''
            push = subprocess.run(
                ['git', '-C', workdir, 'push', 'origin', branch],
                capture_output=True, text=True, timeout=180, env=env,
            )
            if push.returncode != 0:
                _logger.warning('odooclaw: repo push failed: %s', push.stderr.strip())
                return ''
            head = subprocess.run(
                ['git', '-C', workdir, 'rev-parse', 'HEAD'],
                capture_output=True, text=True, timeout=30, env=env,
            )
            sha = head.stdout.strip()
            self.snapshot = json.dumps(
                dict(json.loads(self.snapshot or '{}'), repo_commit=sha), default=str
            )
            return sha
        except Exception:  # noqa: BLE001 - a push must never break an apply
            _logger.warning('odooclaw: repo push crashed for %s', module_name, exc_info=True)
            return ''
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    @staticmethod
    def _parse_author(author):
        match = re.match(r'\s*(.*?)\s*<([^>]+)>\s*$', author or '')
        if match:
            return match.group(1) or 'OdooClaw', match.group(2)
        return author or 'OdooClaw', 'odooclaw@example.com'

    def _apply_payload(self, payload, created_views=None):
        self.ensure_one()
        if self.kind == 'field':
            return self._apply_field(payload)
        if self.kind == 'view':
            return self._apply_view(payload, created_views)
        if self.kind == 'action':
            return self._apply_action(payload)
        if self.kind == 'menu':
            return self._apply_menu(payload)
        if self.kind == 'module':
            return self._apply_module(payload)
        raise UserError(_('Unsupported change kind: %s', self.kind))

    def _apply_field(self, payload):
        items = payload.get('field')
        if isinstance(items, dict):
            return self._apply_single_field(items)
        if isinstance(items, list):
            return {
                'kind': 'fields',
                'fields': [self._apply_single_field(item) for item in items],
                'existed': False,
            }
        return self._apply_single_field(payload)

    def _apply_single_field(self, payload):
        existing = self.env['ir.model.fields'].sudo().search([
            ('model', '=', payload['model']),
            ('name', '=', payload['name']),
        ], limit=1)
        if existing:
            # Only reachable on a reapply: validation refuses a new field that
            # already exists, but a reapplied change must skip what survived
            # instead of dying on the duplicate.
            return {
                'kind': 'field',
                'model': payload['model'],
                'name': payload['name'],
                'field_id': existing.id,
                'view_id': False,
                'existed': True,
            }
        model = self.env['ir.model'].sudo()._get(payload['model'])
        field = self.env['ir.model.fields'].sudo().create({
            'model_id': model.id,
            'name': payload['name'],
            'field_description': payload.get('field_description') or payload['name'],
            'ttype': payload['ttype'],
            'required': bool(payload.get('required')),
            'help': payload.get('help') or False,
            'state': 'manual',
        })
        if payload.get('ttype') == 'selection':
            for value, label in payload.get('selection') or []:
                self.env['ir.model.fields.selection'].sudo().create({
                    'field_id': field.id,
                    'value': str(value),
                    'name': str(label),
                })
        view = self._place_field_in_form(
            payload['model'], field, payload.get('insert_after')
        )
        return {
            'kind': 'field',
            'model': payload['model'],
            'name': payload['name'],
            'field_id': field.id,
            'view_id': view.id if view else False,
            'existed': False,
        }

    def _place_field_in_form(self, model_name, field, anchor=None):
        """Insert the new field into the model's default form view.

        A manual field that is not placed anywhere is invisible in the UI, so
        the field change also creates an inherited view. The anchor is the
        requested insert_after when it exists on the model, otherwise the first
        of partner_id/name/user_id present; the insertion goes right after it.
        """
        view = self.env['ir.ui.view'].sudo().search([
            ('model', '=', model_name),
            ('type', '=', 'form'),
            ('inherit_id', '=', False),
        ], order='priority, id', limit=1)
        if not view:
            return None
        model_fields = self.env[model_name]._fields
        chosen = anchor if anchor and anchor in model_fields else None
        if not chosen:
            for candidate in ('partner_id', 'name', 'user_id'):
                if candidate in model_fields:
                    chosen = candidate
                    break
        if not chosen:
            return None
        arch = (
            '<data><field name="%s" position="after">'
            '<field name="%s"/></field></data>'
        ) % (chosen, field.name)
        new_view = self.env['ir.ui.view'].sudo().create({
            'name': 'odooclaw.%s.%s' % (model_name, field.name),
            'model': model_name,
            'inherit_id': view.id,
            'arch': arch,
            'priority': 99,
        })
        self.env['ir.ui.view'].flush_model()
        self.env.registry.clear_cache()
        return new_view

    def _apply_view(self, payload, created_views=None):
        # The fields are checked before any record exists: Odoo creates a view
        # whose arch names a missing field without complaining, and the broken
        # view then breaks the model it is attached to.
        self._check_view_fields(payload)
        inherit = False
        if payload.get('inherit_xmlid'):
            inherit = self.env.ref(payload['inherit_xmlid']).id
        elif payload.get('inherit_id'):
            inherit = int(payload['inherit_id'])
        with self.env.cr.savepoint():
            view = self.env['ir.ui.view'].sudo().create({
                'name': payload.get('name') or 'odooclaw.view',
                'model': payload['model'],
                'inherit_id': inherit,
                'arch': payload['arch'],
                'priority': int(payload.get('priority') or 99),
            })
            if created_views is not None:
                created_views.append(view.id)
            self.env['ir.ui.view'].flush_model()
            self.env.registry.clear_cache()
            # A field change auto-places its field after a default anchor. When an
            # explicit view change places the same field, drop that auto view so
            # the field is not rendered twice.
            for field_name in re.findall(r'<field\s+name="(x_[^"]+)"', payload['arch']):
                auto = self.env['ir.ui.view'].sudo().search([
                    ('name', '=', 'odooclaw.%s.%s' % (payload['model'], field_name)),
                ], limit=1)
                if auto:
                    auto.unlink()
                    self.env['ir.ui.view'].flush_model()
                    self.env.registry.clear_cache()
        return {'kind': 'view', 'view_id': view.id, 'existed': False}

    def _check_view_fields(self, payload):
        """Refuse an arch that names fields the target model does not have.

        Suggestions come from the model's own field names so the caller can fix
        the arch without guessing. Runs at apply time, after the fields an
        earlier change added may already exist.
        """
        problems = []
        self._collect_unknown_view_fields(
            (payload.get('model') or '').strip(), payload.get('arch'), problems
        )
        if not problems:
            return
        hints = []
        for model_name, field_name in problems:
            available = sorted(self.env[model_name].sudo().fields_get())
            matches = difflib.get_close_matches(
                field_name, available, n=3, cutoff=0.5
            )
            label = f'{model_name}.{field_name}'
            if matches:
                joined = ' or '.join(matches)
                label = f'{label} (did you mean {joined}?)'
            hints.append(label)
        raise UserError(_(
            'The view arch references fields that do not exist: %(fields)s. '
            'No view was created.',
            fields='; '.join(hints),
        ))

    def _collect_unknown_view_fields(self, model_name, arch, problems):
        """Walk the arch keeping the model each <field> belongs to.

        Fields inside an x2many subview belong to the comodel, not to the view
        model, so the walk follows the relation before checking the children.
        """
        if not model_name or not arch:
            raise UserError(_('View payload requires model and arch.'))
        if model_name not in self.env:
            raise UserError(_('Unknown model: %s', model_name))
        try:
            tree = etree.fromstring(arch)
        except Exception as error:  # noqa: BLE001
            raise UserError(_('The view arch is not valid XML: %s', error)) from error
        self._walk_view_fields(model_name, tree, problems, {})

    # Tags that open a subview for the field that contains them. A <field>
    # inside one of these belongs to the comodel, never to the view model.
    SUBVIEW_TAGS = ('tree', 'list', 'form', 'kanban', 'graph', 'pivot',
                    'calendar', 'activity', 'map', 'gantt', 'cohort')

    def _view_fields_info(self, model_name, infos):
        info = infos.get(model_name)
        if info is None:
            info = infos[model_name] = self.env[model_name].sudo().fields_get()
        return info

    def _walk_view_fields(self, model_name, node, problems, infos):
        """Walk a container node, checking every <field> it contains."""
        for child in node:
            self._walk_view_field(model_name, child, problems, infos)

    def _walk_view_field(self, model_name, node, problems, infos):
        """Check one node of the arch against the model that owns it.

        A field nested in a subview is a field of the comodel. A field that
        carries a position attribute is an inheritance marker: it names an
        existing field of the parent view to place content around, so its name
        is checked against the view model and its children are inserted as
        siblings of that same model. The single case where a marker targets a
        comodel is position="inside" on a relational field, because the content
        then goes into the field itself, which for an x2many is its subview.
        """
        if node.tag != 'field':
            self._walk_view_fields(model_name, node, problems, infos)
            return
        name = node.get('name')
        if not name:
            return
        meta = self._view_fields_info(model_name, infos).get(name)
        if meta is None:
            problem = (model_name, name)
            if problem not in problems:
                problems.append(problem)
            return
        if not len(node):
            return
        relation = meta.get('relation')
        follows_relation = bool(relation and relation in self.env)
        position = node.get('position')
        if position == 'inside' and follows_relation:
            self._walk_view_fields(relation, node, problems, infos)
            return
        if position:
            # An anchor on a plain field has no subview, so its children are
            # not data fields of any model and are not checked. On a relational
            # anchor they are siblings in the current model, except an explicit
            # subview container, which targets the comodel.
            if not follows_relation:
                return
            for child in node:
                if child.tag in self.SUBVIEW_TAGS:
                    self._walk_view_fields(relation, child, problems, infos)
                else:
                    self._walk_view_field(model_name, child, problems, infos)
            return
        if follows_relation:
            self._walk_view_fields(relation, node, problems, infos)

    def _apply_action(self, payload):
        model = self.env['ir.model'].sudo()._get(payload['model'])
        action = self.env['ir.actions.server'].sudo().create({
            'name': payload.get('name') or 'OdooClaw action',
            'model_id': model.id,
            'state': 'code',
            'code': payload['code'],
        })
        return {'kind': 'action', 'action_id': action.id, 'existed': False}

    def _apply_menu(self, payload):
        parent = False
        if payload.get('parent_xmlid'):
            parent = self.env.ref(payload['parent_xmlid']).id
        action_record = False
        if payload.get('action_xmlid'):
            action_record = self.env.ref(payload['action_xmlid'])
        menu = self.env['ir.ui.menu'].sudo().create({
            'name': payload['name'],
            'parent_id': parent,
            'action': action_record and '%s,%s' % (action_record._name, action_record.id) or False,
            'sequence': int(payload.get('sequence') or 99),
        })
        return {'kind': 'menu', 'menu_id': menu.id, 'existed': False}

    def _module_paths(self):
        """Find the writable private addons dir and the auto addons dir that
        holds the symlinks. Doodba links <auto>/<module> to
        ../../custom/src/private/<module>; other deployments put the private
        dir directly in the addons path."""
        import odoo

        paths = list(odoo.addons.__path__)
        private = next(
            (p for p in paths if os.path.basename(os.path.normpath(p)) == 'private'),
            None,
        )
        auto_dir = next(
            (
                p
                for p in paths
                if os.path.basename(os.path.normpath(p)) == 'addons' and os.access(p, os.W_OK)
            ),
            None,
        )
        if not private:
            for addons_dir in paths:
                try:
                    entries = os.listdir(addons_dir)
                except OSError:
                    continue
                for entry in entries:
                    link = os.path.join(addons_dir, entry)
                    if not os.path.islink(link):
                        continue
                    target = os.path.realpath(link)
                    parent = os.path.dirname(target)
                    if os.path.basename(parent) == 'private':
                        return parent, addons_dir
        return private, auto_dir or private

    @staticmethod
    def _read_module_file(full):
        try:
            with open(full, 'r', encoding='utf-8') as handle:
                return handle.read()
        except (OSError, UnicodeDecodeError):
            return None

    @staticmethod
    def _manifest_signature(content):
        """Manifest content without its version, for comparing two manifests.

        A reapply bumps the version on purpose, so comparing the raw text would
        make every reapply look like a content change and bump forever.
        """
        try:
            manifest = ast.literal_eval(content)
        except (ValueError, SyntaxError):
            return content
        if not isinstance(manifest, dict):
            return content
        manifest = dict(manifest)
        manifest.pop('version', None)
        return pprint.pformat(manifest, width=100, sort_dicts=True)

    @staticmethod
    def _bump_version(content):
        """Raise the last version component so Odoo reloads the module."""
        try:
            manifest = ast.literal_eval(content)
        except (ValueError, SyntaxError):
            return content
        if not isinstance(manifest, dict):
            return content
        version = str(manifest.get('version') or '18.0.1.0.0')
        parts = version.split('.')
        try:
            parts[-1] = str(int(parts[-1]) + 1)
        except ValueError:
            parts.append('1')
        manifest['version'] = '.'.join(parts)
        return pprint.pformat(manifest, width=100, sort_dicts=False) + '\n'

    def _module_file_diff(self, path, files):
        """Payload files whose content differs from the copy on disk."""
        changed = []
        for rel, content in sorted(files.items()):
            disk = self._read_module_file(os.path.join(path, rel))
            if disk is None:
                changed.append(rel)
            elif rel == '__manifest__.py':
                if self._manifest_signature(disk) != self._manifest_signature(content):
                    changed.append(rel)
            elif disk != content:
                changed.append(rel)
        return changed

    def _manifest_version(self, path):
        content = self._read_module_file(os.path.join(path, '__manifest__.py'))
        if not content:
            return ''
        try:
            manifest = ast.literal_eval(content)
        except (ValueError, SyntaxError):
            return ''
        if not isinstance(manifest, dict):
            return ''
        return str(manifest.get('version') or '')

    def _sync_module_files(self, path, files):
        """Write the payload files under path, bumping the version if needed.

        A module directory left from an earlier apply keeps the old manifest
        and the old files, so Odoo sees nothing new. The per file comparison
        rewrites what changed and raises the version, and leaves an identical
        module untouched.
        """
        existed = os.path.isdir(path)
        changed = self._module_file_diff(path, files) if existed else sorted(files)
        if existed and not changed:
            return {
                'existed': True,
                'changed': [],
                'version': self._manifest_version(path),
            }
        if not existed:
            os.makedirs(path, exist_ok=True)
        files = dict(files)
        if existed:
            files['__manifest__.py'] = self._bump_version(files['__manifest__.py'])
        for rel, content in files.items():
            full = os.path.join(path, rel)
            folder = os.path.dirname(full)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(full, 'w', encoding='utf-8') as handle:
                handle.write(content)
        return {
            'existed': existed,
            'changed': changed,
            'version': self._manifest_version(path),
        }

    def _apply_module(self, payload):
        module_name = payload['module']
        files = payload['files']
        private, auto_dir = self._module_paths()
        if not private:
            raise UserError(_('No writable private addons path is configured.'))
        path = os.path.join(private, module_name)
        sync = self._sync_module_files(path, files)
        link = os.path.join(auto_dir, module_name)
        if not os.path.lexists(link):
            os.symlink(os.path.relpath(path, auto_dir), link)
        self.env['ir.module.module'].update_list()
        module = self.env['ir.module.module'].search([('name', '=', module_name)], limit=1)
        if not module:
            raise UserError(_('Module %s was not found after update_list.', module_name))
        if module.state == 'installed':
            # Identical files need no upgrade: Odoo would reload the same code.
            if sync['changed'] or not sync['existed']:
                module.button_immediate_upgrade()
        else:
            module.button_immediate_install()
        self.env.registry.clear_cache()
        if module.state != 'installed':
            raise UserError(
                _('Module %(name)s did not reach the installed state (%(state)s).', name=module_name, state=module.state)
            )
        return {
            'kind': 'module',
            'module': module_name,
            'path': path,
            'existed': sync['existed'],
            'changed': bool(sync['changed']),
            'files_changed': sync['changed'],
            'version': sync['version'],
            'state': module.state,
        }

    def action_rollback(self):
        for change in self:
            if change.status == 'rolled_back':
                # A retried rollback is a no-op, not a failure: the artifact
                # is already gone and the ledger already says so.
                continue
            # Same guard as the apply: a member of a batch is rolled back by
            # the batch, in reverse order, as one unit.
            if change.batch_id and not self.env.context.get('skip_batch_guard'):
                raise UserError(_(
                    'Change %(reference)s belongs to batch %(batch)s: roll '
                    'the batch back as a whole, not the change alone.',
                    reference=change.reference, batch=change.batch_id.reference,
                ))
            if change.status != 'applied':
                raise UserError(_('Only applied changes can be rolled back.'))
            snapshot = json.loads(change.snapshot or '{}')
            change._rollback_snapshot(snapshot)
            change.write({
                'status': 'rolled_back',
                'rolled_back_at': fields.Datetime.now(),
            })
        return True

    def _rollback_snapshot(self, snapshot):
        self.ensure_one()
        kind = snapshot.get('kind')
        if kind == 'field':
            if snapshot.get('view_id'):
                view = self.env['ir.ui.view'].sudo().browse(snapshot['view_id']).exists()
                if view:
                    view.unlink()
                self.env.registry.clear_cache()
            field = self.env['ir.model.fields'].sudo().browse(snapshot['field_id']).exists()
            if field:
                field.unlink()
            return
        if kind == 'fields':
            for item in snapshot.get('fields', []):
                field = self.env['ir.model.fields'].sudo().browse(item.get('field_id')).exists()
                if field:
                    field.unlink()
            return
        if kind == 'module':
            module = self.env['ir.module.module'].sudo().search([
                ('name', '=', snapshot.get('module') or ''),
            ], limit=1)
            if module and module.state == 'installed':
                module.button_immediate_uninstall()
            path = snapshot.get('path')
            if path and os.path.isdir(path):
                shutil.rmtree(path)
            self.env['ir.module.module'].update_list()
            self.env.registry.clear_cache()
            return
        if kind == 'view':
            view = self.env['ir.ui.view'].sudo().browse(snapshot['view_id']).exists()
            if view:
                view.unlink()
            self.env.registry.clear_cache()
            return
        if kind == 'action':
            action = self.env['ir.actions.server'].sudo().browse(snapshot['action_id']).exists()
            if action:
                action.unlink()
            return
        if kind == 'menu':
            menu = self.env['ir.ui.menu'].sudo().browse(snapshot['menu_id']).exists()
            if menu:
                menu.unlink()
            return
        raise UserError(_('Unknown snapshot kind: %s', kind))
