from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models
from odoo.exceptions import AccessError

EXPENSE_TYPES = ('expense', 'expense_other', 'expense_depreciation')
PURCHASE_TYPES = ('in_invoice', 'in_refund', 'in_receipt')


class BranchDailyReport(models.TransientModel):
    _name = 'branch.daily.report'
    _description = 'تقرير نهاية اليوم للفرع'

    # محسوب وغير قابل للتعديل: التقرير لحركات اليوم الحالي فقط
    date = fields.Date('التاريخ', compute='_compute_date')
    company_id = fields.Many2one(
        'res.company', 'الفرع', required=True, default=lambda self: self.env.company,
        domain="[('id', 'in', allowed_company_ids)]")
    allowed_company_ids = fields.Many2many('res.company', compute='_compute_allowed_company_ids')
    only_mine = fields.Boolean(
        'عملياتي فقط', help='يعرض فقط ما سجّله المستخدم الحالي بدل كل عمليات الفرع.')

    @api.depends_context('uid')
    def _compute_date(self):
        self.date = fields.Date.context_today(
            self.with_context(tz=self.env.user.tz or 'Asia/Riyadh'))

    @api.depends_context('uid')
    def _compute_allowed_company_ids(self):
        self.allowed_company_ids = self.env.user.company_ids

    def _compute_display_name(self):
        for wizard in self:
            wizard.display_name = f'تقرير نهاية اليوم - {wizard.sudo().company_id.name} - {wizard.date}'

    def action_print(self):
        self.ensure_one()
        return self.env.ref('branch_daily_report.action_report_pdf').report_action(self, config=False)

    def action_preview(self):
        self.ensure_one()
        return self.env.ref('branch_daily_report.action_report_html').report_action(self, config=False)

    # ------------------------------------------------------------------
    # النطاق
    # ------------------------------------------------------------------
    def _day_bounds_utc(self):
        """بداية ونهاية اليوم بتوقيت المستخدم، محوّلة إلى UTC."""
        tz = pytz.timezone(self.env.user.tz or 'Asia/Riyadh')

        def to_utc(day):
            return tz.localize(datetime.combine(day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        return to_utc(self.date), to_utc(self.date + timedelta(days=1))

    def _scope(self, prefix=''):
        """الفرع + التاريخ + الدفاتر المسموحة، لأي نموذج محاسبي."""
        domain = [
            (prefix + 'company_id', '=', self.company_id.id),
            (prefix + 'date', '=', self.date),
        ]
        journals = self.env.user.sudo().daily_report_journal_ids
        if journals:
            domain.append((prefix + 'journal_id', 'in', journals.ids))
        return domain

    def _mine(self, prefix=''):
        if not self.only_mine:
            return []
        uid = self.env.uid
        return ['|', (prefix + 'create_uid', '=', uid),
                (prefix + 'expense_ids.employee_id.user_id', '=', uid)]

    # ------------------------------------------------------------------
    # الأقسام
    # ------------------------------------------------------------------
    def _pos_domain(self):
        start, end = self._day_bounds_utc()
        domain = [
            ('company_id', '=', self.company_id.id),
            ('date_order', '>=', start), ('date_order', '<', end),
        ]
        configs = self.env.user.sudo().daily_report_pos_config_ids
        if configs:
            domain.append(('config_id', 'in', configs.ids))
        if self.only_mine:
            domain.append(('user_id', '=', self.env.uid))
        return domain

    def _get_sales(self):
        """إيراد نقاط البيع المرحّل اليوم على حسابات من نوع «دخل» (بدون الضريبة)."""
        domain = [
            ('company_id', '=', self.company_id.id), ('date', '=', self.date),
            ('parent_state', '=', 'posted'), ('account_id.account_type', '=', 'income'),
        ]
        # قيد إقفال الجلسة + فواتير نقاط البيع + عكس الطلب الذي فُوتر بعد الإقفال
        paths = ('move_id.pos_session_ids', 'move_id.pos_order_ids', 'move_id.reversed_pos_order_id')
        domain += ['|', '|'] + [(path, '!=', False) for path in paths]
        configs = self.env.user.sudo().daily_report_pos_config_ids
        if configs:
            domain += ['|', '|'] + [(f'{path}.config_id', 'in', configs.ids) for path in paths]
        if self.only_mine:
            domain += ['|', '|'] + [(f'{path}.user_id', '=', self.env.uid) for path in paths]
        lines = self.env['account.move.line'].sudo().search(domain)
        rows = [{
            'account': account.with_company(self.company_id).display_name,
            'amount': -sum(account_lines.mapped('balance')),
        } for account, account_lines in lines.grouped('account_id').items()]
        return {'rows': rows, 'total': sum(r['amount'] for r in rows)}

    def _payment_domain(self):
        # دفعات جلسات نقاط البيع محسوبة ضمن المبيعات، ودفعات تطبيق المصروفات ضمن النفقات
        domain = self._scope() + [
            ('pos_session_id', '=', False),
            # في أودو 19 قد تكون الدفعة المؤكدة بلا قيد محاسبي
            '|', ('move_id', '=', False), ('move_id.expense_ids', '=', False)]
        if self.only_mine:
            domain.append(('create_uid', '=', self.env.uid))
        return domain

    def _get_vouchers(self, payment_type, partner_type):
        payments = self.env['account.payment'].sudo().search(
            self._payment_domain() + [
                ('payment_type', '=', payment_type), ('partner_type', '=', partner_type),
                ('state', 'in', ('in_process', 'paid'))],
            order='id')
        rows = [{
            'name': pay.name or '',
            'partner': pay.partner_id.name or '',
            'memo': pay.memo or '',
            'journal': pay.journal_id.name,
            'amount': abs(pay.amount_company_currency_signed),
            'is_expense': any(line.account_id.account_type in EXPENSE_TYPES
                              for line in pay.move_id.line_ids),
        } for pay in payments]
        return {'rows': rows, 'total': sum(r['amount'] for r in rows),
                'expense_total': sum(r['amount'] for r in rows if r['is_expense'])}

    def _get_expenses(self):
        """كل بنود تطبيق المصروفات، وكل ما رُحّل على حسابات المصروفات من سندات وقيود."""
        company = self.company_id
        lines = self.env['account.move.line'].sudo().search(
            self._scope('move_id.') + self._mine('move_id.') + [
                ('parent_state', '=', 'posted'),
                '|', ('account_id.account_type', 'in', EXPENSE_TYPES),
                '&', ('expense_id', '!=', False), ('tax_line_id', '=', False),
                ('move_id.pos_session_ids', '=', False),
                ('move_id.journal_id', '!=', company.account_stock_journal_id.id),
                '|', ('move_id.move_type', '=', 'entry'),
                '&', ('move_id.move_type', '=', 'in_receipt'), ('move_id.expense_ids', '!=', False),
            ], order='move_id, id')
        rows = []
        for line in lines:
            move = line.move_id
            if move.expense_ids:
                source = 'تطبيق المصروفات'
            elif move.origin_payment_id:
                source = 'سند صرف'
            elif move.statement_line_id:
                source = 'حركة صندوق/بنك'
            else:
                source = 'قيد يومية'
            rows.append({
                'name': move.name or '',
                'source': source,
                'label': line.expense_id.name or move.origin_payment_id.memo or line.name or move.ref or '',
                'person': line.expense_id.employee_id.name or line.partner_id.name or '',
                'account': line.account_id.with_company(company).display_name,
                'amount': line.balance,
            })
        tax = sum(
            line.balance for line in lines.move_id.line_ids
            if line.tax_line_id.type_tax_use == 'purchase'
            and line not in lines)
        net = sum(r['amount'] for r in rows)
        return {'rows': rows, 'net': net, 'tax': tax, 'total': net + tax}

    def _get_purchases(self):
        moves = self.env['account.move'].sudo().search(
            self._scope() + self._mine() + [
                ('state', '=', 'posted'), ('move_type', 'in', PURCHASE_TYPES),
                ('expense_ids', '=', False),
            ], order='id')
        # القيم الموقّعة سالبة لفواتير الموردين، فنعكسها ليظهر المرتجع بالسالب
        rows = [{
            'name': move.name or '',
            'partner': move.partner_id.name or '',
            'ref': move.ref or '',
            'net': -move.amount_untaxed_signed,
            'tax': -move.amount_tax_signed,
            'total': -move.amount_total_signed,
        } for move in moves]
        return {'rows': rows, **{k: sum(r[k] for r in rows) for k in ('net', 'tax', 'total')}}

    def _entry_domain(self):
        """القيود اليدوية فقط، دون ما ينشئه النظام آليًا."""
        company = self.company_id
        automatic = (company.account_stock_journal_id | company.currency_exchange_journal_id
                     | company.tax_cash_basis_journal_id)
        return self._scope() + self._mine() + [
            ('move_type', '=', 'entry'),
            ('journal_id.type', '=', 'general'),
            ('journal_id', 'not in', automatic.ids),
            ('origin_payment_id', '=', False),
            ('statement_line_id', '=', False),
            ('pos_session_ids', '=', False),
            ('pos_payment_ids', '=', False),
            ('reversed_pos_order_id', '=', False),
        ]

    def _get_entries(self):
        moves = self.env['account.move'].sudo().search(
            self._entry_domain() + [('state', '=', 'posted')], order='id')
        entries = []
        for move in moves:
            lines = [{
                'account': line.account_id.with_company(self.company_id).display_name,
                'label': line.name or '',
                'partner': line.partner_id.name or '',
                'debit': line.debit,
                'credit': line.credit,
            } for line in move.line_ids if line.display_type not in ('line_section', 'line_subsection', 'line_note')]
            entries.append({
                'name': move.name or '', 'ref': move.ref or '', 'journal': move.journal_id.name,
                'lines': lines, 'total': sum(l['debit'] for l in lines),
                'is_expense': any(l.account_id.account_type in EXPENSE_TYPES for l in move.line_ids),
            })
        return {'entries': entries, 'total': sum(e['total'] for e in entries),
                'expense_total': sum(e['total'] for e in entries if e['is_expense'])}

    def _get_pending(self):
        """حركات اليوم غير المحسوبة في التقرير، لينتبه لها الموظف."""
        env = self.env
        expense_domain = [
            ('company_id', '=', self.company_id.id), ('date', '=', self.date),
            ('state', 'in', ('draft', 'submitted', 'approved')), ('account_move_id', '=', False)]
        if self.only_mine:
            expense_domain.append(('employee_id.user_id', '=', env.uid))
        counts = [
            ('طلبات نقاط بيع مدفوعة لم تُقفل جلستها', env['pos.order'].sudo().search_count(
                self._pos_domain() + [('state', '=', 'paid'), ('account_move', '=', False)])),
            ('دفعات عملاء/موردين مسودة', env['account.payment'].sudo().search_count(
                self._payment_domain() + [('state', '=', 'draft')])),
            ('مبالغ مستردة لعملاء أو من موردين', env['account.payment'].sudo().search_count(
                self._payment_domain() + [
                    ('state', 'in', ('in_process', 'paid')),
                    '|', '&', ('payment_type', '=', 'outbound'), ('partner_type', '=', 'customer'),
                    '&', ('payment_type', '=', 'inbound'), ('partner_type', '=', 'supplier')])),
            ('مصروفات لم تُرحّل', env['hr.expense'].sudo().search_count(expense_domain)),
            ('فواتير مشتريات مسودة', env['account.move'].sudo().search_count(
                self._scope() + self._mine() + [
                    ('state', '=', 'draft'), ('move_type', 'in', PURCHASE_TYPES),
                    ('expense_ids', '=', False)])),
            ('قيود متنوعة مسودة', env['account.move'].sudo().search_count(
                self._entry_domain() + [('state', '=', 'draft')])),
        ]
        return [(label, count) for label, count in counts if count]

    def _get_report_data(self):
        self.ensure_one()
        # القراءة تتم بصلاحية النظام، لذلك نتحقق هنا أن الفرع مسموح للمستخدم
        if self.company_id not in self.env.user.company_ids:
            raise AccessError('ليست لديك صلاحية على هذا الفرع.')
        user = self.env.user.sudo()
        return {
            'currency': self.company_id.sudo().currency_id,
            'sales': self._get_sales(),
            'receipts': self._get_vouchers('inbound', 'customer'),
            'payments': self._get_vouchers('outbound', 'supplier'),
            'expenses': self._get_expenses(),
            'purchases': self._get_purchases(),
            'entries': self._get_entries(),
            'pending': self._get_pending(),
            'journals': ('، '.join(user.daily_report_journal_ids.mapped('name'))),
            'configs': ('، '.join(user.daily_report_pos_config_ids.mapped('name'))),
            'printed_at': fields.Datetime.context_timestamp(
                self.with_context(tz=user.tz or 'Asia/Riyadh'), fields.Datetime.now()
            ).strftime('%Y-%m-%d %H:%M'),
        }


class ReportBranchDaily(models.AbstractModel):
    _name = 'report.branch_daily_report.report_document'
    _description = 'قالب تقرير نهاية اليوم'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['branch.daily.report'].browse(docids)
        docs.check_access('read')
        return {'doc_ids': docids, 'doc_model': 'branch.daily.report', 'docs': docs,
                'report_data': {doc.id: doc._get_report_data() for doc in docs}}
