import json
import logging

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

BATCH_STATUSES = [
    ('draft', 'Draft'),
    ('validated', 'Validated'),
    ('applied', 'Applied'),
    ('rolled_back', 'Rolled back'),
    ('failed', 'Failed'),
    ('discarded', 'Discarded'),
]

BATCH_KINDS = [
    ('mixed', 'Mixed changes'),
    ('module', 'Single module'),
]

# Only these statuses may be discarded: a batch that reached `applied` is
# rolled back artifact by artifact, and a `rolled_back` batch keeps its
# members linked as the audit trail of the rollback (B1, Seguridad r2).
DISCARDABLE_STATUSES = ('draft', 'validated', 'failed')


class OdooClawBatch(models.Model):
    """A set of changes applied as one unit and rolled back as one unit.

    The batch lives in the ledger so the rollback survives the run that made
    the request; the gateway keeps only a pointer (id + reference) in the
    session. A mixed batch applies inside a single savepoint: either every
    artifact exists afterwards or none does. A module cannot join that
    savepoint (``button_immediate_install`` commits and reloads the registry),
    so a module batch holds exactly that one module change.
    """

    _name = 'odooclaw.batch'
    _description = 'OdooClaw change batch'
    _order = 'id desc'

    name = fields.Char(required=True)
    reference = fields.Char(readonly=True, copy=False, default='/')
    session_key = fields.Char(
        help='Gateway session that built the batch (channel:chat_id), for tracing.',
    )
    status = fields.Selection(BATCH_STATUSES, required=True, default='draft')
    kind = fields.Selection(BATCH_KINDS, required=True, default='mixed')
    change_ids = fields.One2many('odooclaw.change', 'batch_id', string='Changes')
    proof = fields.Text(
        readonly=True,
        help='JSON proof of every applied change, in application order.',
    )
    note = fields.Text()
    applied_at = fields.Datetime(readonly=True)
    rolled_back_at = fields.Datetime(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('reference', '/') == '/':
                vals['reference'] = (
                    self.env['ir.sequence'].next_by_code('odooclaw.batch') or '/'
                )
        return super().create(vals_list)

    def link_changes(self, changes):
        """Attach changes to this batch, in order, after checking the rules.

        Rejections happen before anything is written: an empty or repeated
        list, a change that is already applied or rolled back, a change that
        belongs to another batch, and a module mixed with anything else all
        raise with the reason.
        """
        self.ensure_one()
        if isinstance(changes, (list, tuple)):
            changes = self.env['odooclaw.change'].concat(*changes)
        if not changes:
            raise UserError(_('A batch needs at least one change.'))
        ids = changes.ids
        if len(set(ids)) != len(ids):
            raise UserError(_('A batch cannot list the same change twice.'))
        for change in changes:
            if change.status in ('applied', 'rolled_back'):
                raise UserError(_(
                    'Change %(reference)s is %(status)s and cannot join a batch.',
                    reference=change.reference, status=change.status,
                ))
            if change.batch_id and change.batch_id != self:
                # A member of a FAILED or DISCARDED batch is free again: the
                # batch never produced artifacts, so the change is not lost,
                # it is being retried. Every other case is a real conflict.
                if change.batch_id.status not in ('failed', 'discarded'):
                    raise UserError(_(
                        'Change %(reference)s already belongs to batch %(batch)s.',
                        reference=change.reference, batch=change.batch_id.reference,
                    ))
        kinds = set(changes.mapped('kind'))
        if 'module' in kinds and (len(kinds) > 1 or len(changes) > 1):
            raise UserError(_(
                'A module change cannot share a batch with other changes: '
                'installing a module commits and reloads the registry, so it '
                'cannot be part of an all-or-nothing unit. Apply the module '
                'as its own batch.'
            ))
        for position, change in enumerate(changes, start=1):
            vals = {'batch_id': self.id, 'batch_sequence': position}
            # A member coming from a FAILED batch is retried: it goes back to
            # draft so this batch re-validates its payload instead of trusting
            # the old failure. A member of a DISCARDED batch was already
            # reset by the discard and keeps its status.
            if change.status == 'failed' and change.batch_id and change.batch_id.status == 'failed':
                vals['status'] = 'draft'
            change.write(vals)
        self.write({'kind': 'module' if kinds == {'module'} else 'mixed'})
        return True

    def action_apply(self):
        """Apply every change of the batch as one unit.

        Mixed batches run inside one savepoint: the first failure rolls the
        whole unit back and leaves the other changes validated, with only the
        failing one marked failed. Module batches apply the single module
        directly: its install commits by nature.
        """
        for batch in self:
            changes = batch.change_ids.sorted('batch_sequence')
            if not changes:
                raise UserError(_('An empty batch cannot be applied.'))
            if batch.status == 'applied':
                continue
            # I2: every change is validated before the first write, so an
            # invalid member cancels the batch without touching anything.
            for change in changes:
                if change.status == 'draft':
                    change.action_validate()
                elif change.status != 'validated':
                    raise UserError(_(
                        'Change %(reference)s is %(status)s and cannot be '
                        'applied in a batch.',
                        reference=change.reference, status=change.status,
                    ))
            if batch.kind == 'module':
                batch._apply_module_unit(changes)
            else:
                batch._apply_mixed_unit(changes)
        return True

    def _apply_module_unit(self, changes):
        self.ensure_one()
        try:
            changes.with_context(skip_batch_guard=True).action_apply()
        except Exception as error:  # noqa: BLE001 - the batch must record why
            self.write({'status': 'failed', 'note': str(error)})
            raise
        self.write({
            'status': 'applied',
            'applied_at': fields.Datetime.now(),
            'proof': self._aggregate_proof(changes),
        })

    def _apply_mixed_unit(self, changes):
        self.ensure_one()
        failed_change = None
        try:
            with self.env.cr.savepoint():
                for change in changes:
                    try:
                        change.with_context(skip_batch_guard=True).action_apply()
                    except Exception:
                        failed_change = change
                        raise
        except Exception as error:  # noqa: BLE001 - the batch must record why
            # The savepoint undid every write of the unit, including the
            # failed status the change wrote for itself; record the truth
            # again outside it so the ledger tells what happened.
            self.env.registry.clear_cache()
            with self.env.cr.savepoint():
                if failed_change:
                    failed_change.write({'status': 'failed', 'note': str(error)})
                self.write({'status': 'failed', 'note': str(error)})
            raise
        self.write({
            'status': 'applied',
            'applied_at': fields.Datetime.now(),
            'proof': self._aggregate_proof(changes),
        })

    def _aggregate_proof(self, changes):
        self.ensure_one()
        proofs = []
        for change in changes.sorted('batch_sequence'):
            try:
                proofs.append(json.loads(change.proof or '{}'))
            except ValueError:
                proofs.append({'change': change.reference, 'proof_error': True})
        return json.dumps(proofs, default=str)

    def action_rollback(self):
        """Roll the whole batch back in one call, in reverse order.

        Rolling back an already rolled-back batch is a no-op that answers
        rolled_back: a retried rollback must not turn into a false failure.
        """
        for batch in self:
            if batch.status == 'rolled_back':
                continue
            if batch.status != 'applied':
                raise UserError(_('Only applied batches can be rolled back.'))
            for change in batch.change_ids.sorted('batch_sequence', reverse=True):
                change.with_context(skip_batch_guard=True).action_rollback()
            batch.write({
                'status': 'rolled_back',
                'rolled_back_at': fields.Datetime.now(),
            })
        return True

    def action_discard(self):
        """Give up on a failed (or draft) batch and release its changes.

        A failed batch is a dead end for its members: they keep pointing at
        a batch that will never apply, and the ledger refuses to touch them
        alone. Discarding releases every member so the session can propose
        again, and puts the failed member back to draft so the next attempt
        re-validates its payload instead of trusting the old truth. The
        batch itself is kept, marked discarded, as the audit trail of the
        failed attempt. Discarding is idempotent: a second call changes
        nothing. An applied batch is never discarded — that one is rolled
        back, artifact by artifact. A rolled-back batch is never discarded
        either: its members stay linked to it as the audit trail of the
        rollback, and releasing them would orphan them from the
        action_rollback guard (B1, Seguridad r2).
        """
        for batch in self:
            if batch.status == 'discarded':
                continue
            if batch.status not in DISCARDABLE_STATUSES:
                if batch.status == 'applied':
                    raise UserError(_(
                        'An applied batch is rolled back, not discarded: use '
                        'the rollback to remove its artifacts.'
                    ))
                if batch.status == 'rolled_back':
                    raise UserError(_(
                        'A rolled-back batch keeps its changes linked as the '
                        'audit trail of its rollback: it cannot be discarded.'
                    ))
                raise UserError(_(
                    'Only draft, validated or failed batches can be discarded.'
                ))
            for change in batch.change_ids:
                vals = {'batch_id': False, 'batch_sequence': False}
                if change.status == 'failed':
                    vals['status'] = 'draft'
                    vals['note'] = _('Batch %s failed; the change is free again.') % (
                        batch.reference,
                    )
                change.write(vals)
            batch.write({'status': 'discarded'})
        return True
