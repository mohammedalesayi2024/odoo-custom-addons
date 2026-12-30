from odoo import fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    daily_report_journal_ids = fields.Many2many(
        'account.journal', 'daily_report_user_journal_rel', 'user_id', 'journal_id',
        string='دفاتر الفرع في تقرير نهاية اليوم',
        help='إذا تركته فارغًا يشمل التقرير كل دفاتر الفرع (الشركة).')
    daily_report_pos_config_ids = fields.Many2many(
        'pos.config', 'daily_report_user_pos_rel', 'user_id', 'config_id',
        string='نقاط بيع الفرع في تقرير نهاية اليوم',
        help='إذا تركته فارغًا يشمل التقرير كل نقاط البيع في الفرع (الشركة).')
