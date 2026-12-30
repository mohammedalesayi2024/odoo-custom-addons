from datetime import datetime, timedelta

from freezegun import freeze_time

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from odoo.addons.point_of_sale.tests.common import TestPoSCommon


@tagged('post_install', '-at_install')
class TestBranchDailyReport(TestPoSCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.config = cls.basic_config
        cls.branch = cls.config.company_id
        cls.other = cls.env['res.company'].create({'name': 'فرع آخر'})
        cls.today = fields.Date.context_today(cls.env.user)
        cls.exp_acc = cls.company_data['default_account_expense']
        cls.cash = cls.company_data['default_journal_cash']
        cls.bank = cls.company_data['default_journal_bank']
        cls.misc = cls.company_data['default_journal_misc']
        cls.p = cls.create_product('P', cls.categ_basic, 100.0, 50.0)
        cls.partner = cls.env['res.partner'].create({'name': 'طرف تجريبي'})
        cls.employee_user = cls.env['res.users'].create({
            'name': 'موظف الفرع', 'login': 'branch_emp', 'tz': 'Asia/Riyadh',
            'company_id': cls.branch.id, 'company_ids': [Command.set(cls.branch.ids)],
            'group_ids': [Command.set([
                cls.env.ref('branch_daily_report.group_daily_report').id])],
        })

    def pay(self, kind, amount, post=True, **kw):
        pay = self.env['account.payment'].create({
            'payment_type': kind, 'partner_type': 'customer' if kind == 'inbound' else 'supplier',
            'partner_id': self.partner.id, 'amount': amount, 'date': self.today,
            'journal_id': self.cash.id, **kw})
        if post:
            pay.action_post()
        return pay

    def entry(self, debit_acc, credit_acc, amount, **kw):
        move = self.env['account.move'].create({
            'move_type': 'entry', 'date': self.today, 'journal_id': self.misc.id, **kw,
            'line_ids': [
                Command.create({'account_id': debit_acc.id, 'debit': amount, 'name': 'مدين'}),
                Command.create({'account_id': credit_acc.id, 'credit': amount, 'name': 'دائن'})]})
        move.action_post()
        return move

    def data(self, user=None, **kw):
        user = user or self.employee_user
        return self.env['branch.daily.report'].with_user(user).with_company(self.branch).create({
            'company_id': self.branch.id, **kw})._get_report_data()

    def sell_and_close(self):
        self.open_new_session(0)
        orders = [self.create_ui_order_data([(self.p, 3)], payments=[(self.cash_pm1, 300)]),
                  self.create_ui_order_data([(self.p, 2)], payments=[(self.bank_pm1, 200)]),
                  self.create_ui_order_data([(self.p, -1)], payments=[(self.cash_pm1, -100)]),
                  self.create_ui_order_data([(self.p, 1)], payments=[(self.bank_pm1, 100)],
                                            customer=self.customer, is_invoiced=True)]
        self.env['pos.order'].sync_from_ui(orders)
        session = self.pos_session
        session.post_closing_cash_details(200)
        session.close_session_from_ui()
        self.assertEqual(session.state, 'closed')

    def expense(self, mode, total, post=True):
        emp = self.env['hr.employee'].search([('user_id', '=', self.env.uid), ('company_id', '=', self.branch.id)], limit=1) \
            or self.env['hr.employee'].create({'name': 'سالم', 'company_id': self.branch.id, 'user_id': self.env.uid})
        emp.sudo().work_contact_id = emp.sudo().work_contact_id or self.partner
        product = self.env['product.product'].create({
            'name': 'مصروف', 'can_be_expensed': True, 'standard_price': 0,
            'property_account_expense_id': self.exp_acc.id,
            'supplier_taxes_id': [Command.set(self.company_data['default_tax_purchase'].ids)]})
        exp = self.env['hr.expense'].create({
            'name': 'وقود', 'employee_id': emp.id, 'product_id': product.id, 'date': self.today,
            'total_amount_currency': total, 'payment_mode': mode, 'company_id': self.branch.id,
            'tax_ids': [Command.set(self.company_data['default_tax_purchase'].ids)]})
        if post:
            exp.action_submit()
            exp._do_approve(False)
            action = exp.action_post()
            if exp.state not in ('posted', 'paid', 'in_payment'):
                self.env['hr.expense.post.wizard'].with_context(**{**action['context'], 'active_ids': exp.ids}).create({'accounting_date': self.today}).action_post_entry()
        return exp

    def scenario(self):
        self.sell_and_close()
        self.pay('inbound', 500, memo='دفعة عميل')
        self.pay('outbound', 120, memo='سداد مورد')
        self.pay('outbound', 77, post=False)
        rent = self.pay('outbound', 80, post=False, memo='كهرباء')
        rent.outstanding_account_id = self.cash.default_account_id
        rent.destination_account_id = self.exp_acc
        rent.action_post()
        self.pay('outbound', 33, partner_type='customer', memo='استرداد عميل')
        self.expense('own_account', 115)
        self.expense('company_account', 230)
        self.expense('own_account', 50, post=False)
        cur = self.company_data['default_account_assets']
        self.entry(self.exp_acc, cur, 60, ref='قهوة وضيافة')
        other = self.exp_acc.copy({'account_type': 'expense_other', 'code': '699123'})
        self.entry(other, cur, 25, ref='مصروف آخر')
        self.entry(cur, self.company_data['default_account_revenue'], 40, ref='تسوية')
        self.entry(self.exp_acc, cur, 999, date=self.today - timedelta(days=1))
        for kind, price in (('in_invoice', 1000), ('in_refund', 200)):
            self.env['account.move'].create({
                'move_type': kind, 'partner_id': self.partner.id, 'date': self.today,
                'invoice_date': self.today, 'invoice_line_ids': [Command.create({
                    'name': 'بضاعة', 'price_unit': price, 'account_id': self.exp_acc.id,
                    'tax_ids': [Command.set(self.company_data['default_tax_purchase'].ids)]})]}).action_post()

    def test_totals(self):
        self.scenario()
        d = self.data()
        self.assertEqual(
            d['sales']['total'], 500)  # 300 + 200 - 100 + 100 (مفوتر)
        self.assertEqual(d['receipts']['total'], 500, d['receipts'])
        self.assertAlmostEqual(d['payments']['total'], 120 + 80, msg=d['payments'])
        self.assertAlmostEqual(d['payments']['expense_total'], 80)
        self.assertAlmostEqual(d['expenses']['total'], 115 + 230 + 80 + 60 + 25, msg=d['expenses'])
        self.assertAlmostEqual(d['expenses']['tax'], 45)
        self.assertAlmostEqual(d['purchases']['total'], 920)
        self.assertAlmostEqual(d['purchases']['tax'], 120)
        self.assertEqual(d['entries']['total'], 125, d['entries'])
        self.assertEqual(d['entries']['expense_total'], 85)
        self.assertEqual({k: v for k, v in d['pending']},
                         {'دفعات عملاء/موردين مسودة': 1, 'مصروفات لم تُرحّل': 1,
                          'مبالغ مستردة لعملاء أو من موردين': 1})
        mine = self.data(only_mine=True)
        self.assertFalse(mine['sales']['rows'] or mine['payments']['rows']
                         or mine['expenses']['rows'] or mine['entries']['entries'])

    def test_journal_restriction(self):
        self.scenario()
        self.employee_user.daily_report_journal_ids = self.cash
        d = self.data()
        self.assertEqual(d['receipts']['total'], 500)
        self.assertEqual(d['entries']['total'], 0)
        self.assertEqual(d['purchases']['total'], 0)

    def test_security(self):
        with self.assertRaises(AccessError):
            self.data(company_id=self.other.id)
        plain = self.env['res.users'].create({
            'name': 'x', 'login': 'plain', 'company_id': self.branch.id,
            'company_ids': [Command.set(self.branch.ids)],
            'group_ids': [Command.set([self.env.ref('base.group_user').id])]})
        with self.assertRaises(AccessError):
            self.data(user=plain)
        colleague = self.employee_user.copy({'login': 'colleague'})
        wiz = self.env['branch.daily.report'].with_user(colleague).create({'company_id': self.branch.id})
        with self.assertRaises(AccessError):
            self.env['report.branch_daily_report.report_document'].with_user(self.employee_user)._get_report_values(wiz.ids)

    def test_today_only_local(self):
        """الساعة 00:30 بتوقيت الرياض تتبع اليوم الجديد، ولا يمكن تمرير تاريخ آخر."""
        wiz = self.env['branch.daily.report'].with_user(self.employee_user).create({'company_id': self.branch.id})
        with freeze_time('2026-12-28 21:30:00'):
            wiz.invalidate_recordset()
            self.assertEqual(str(wiz.date), '2026-12-29')
            self.assertEqual(wiz._day_bounds_utc(), (datetime(2026, 12, 28, 21), datetime(2026, 12, 29, 21)))

    def test_open_session_and_direct_cost_expense(self):
        self.open_new_session(0)
        self.env['pos.order'].sync_from_ui([self.create_ui_order_data([(self.p, 3)], payments=[(self.cash_pm1, 300)])])
        self.exp_acc = self.exp_acc.copy({'account_type': 'expense_direct_cost', 'code': '599123'})
        self.expense('company_account', 115)
        d = self.data()
        self.assertEqual(d['sales']['total'], 0)
        self.assertEqual(dict(d['pending']), {'طلبات نقاط بيع مدفوعة لم تُقفل جلستها': 1})
        self.assertAlmostEqual(d['expenses']['total'], 115, msg=d['expenses'])
        self.assertFalse(d['payments']['rows'])

    def test_payment_without_entry(self):
        for kind, amount in (('inbound', 70), ('outbound', 30)):
            pay = self.pay(kind, amount, post=False)
            pay.payment_method_line_id.payment_account_id = False
            pay.outstanding_account_id = False
            pay.action_post()
            self.assertFalse(pay.move_id)
        d = self.data()
        self.assertEqual((d['receipts']['total'], d['payments']['total']), (70, 30))

    def test_render(self):
        self.scenario()
        wiz = self.env['branch.daily.report'].with_user(self.employee_user).with_company(self.branch).create({
            'company_id': self.branch.id})
        html = self.env['ir.actions.report'].with_user(self.employee_user)._render_qweb_html(
            'branch_daily_report.report_document', wiz.ids)[0].decode()
        self.assertIn('كهرباء', html)
        self.assertIn('قهوة وضيافة', html)
