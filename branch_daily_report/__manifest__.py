{
    'name': 'تقرير نهاية اليوم للفرع',
    'summary': 'تقرير يومي للفرع: المبيعات، القبض، الصرف، النفقات، المشتريات، القيود المتنوعة',
    'version': '19.0.1.1.0',
    'author': 'Custom',
    'category': 'Accounting',
    'license': 'LGPL-3',
    'depends': ['account', 'point_of_sale', 'hr_expense'],
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'report/daily_report.xml',
        'views/wizard_views.xml',
        'views/res_users_views.xml',
    ],
    'application': True,
}
