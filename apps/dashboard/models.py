from django.db import models


class CompanyProfile(models.Model):
    """
    The company's name and addresses, edited from Company Settings.
    There is only ever one row - use CompanyProfile.load(). Every page title,
    login screen, letterhead and printout (PI, voucher, payslip, PDFs) reads
    from here, so a change shows up everywhere at once.
    """
    erp_name = models.CharField('Software name', max_length=60, default='NOORSYS GMT ERP',
                                help_text='Shown in the sidebar, browser tab and login screen.')
    company_name = models.CharField(max_length=150, default='Skytex Apparel Limited',
                                    help_text='Printed on every document letterhead.')
    tagline = models.CharField(max_length=150, blank=True,
                               default='(100% Export Oriented Readymade Garments Factory)',
                               help_text='Small line under the company name. Leave blank to hide it.')
    factory_address = models.TextField(
        blank=True,
        default='Industrial Shade 01, Inside Modern National Cotton Mill Ltd.,\n'
                '5-B, Fouzdarhat Industrial Area, Jafrabad, Sitakund, Chattogram',
        help_text='Shown on the login page, table printouts, payslips and PDF reports. One line per row.')
    office_address = models.TextField(
        blank=True,
        default='Foysal Dostogir Complex, Besides CDA Market, Pahartali, Chattogram',
        help_text='Printed on Proforma Invoices and vouchers. Leave blank to use the factory address.')
    phone = models.CharField(max_length=60, blank=True)
    email = models.EmailField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'company settings'
        verbose_name_plural = 'company settings'

    def __str__(self):
        return self.company_name

    def save(self, *args, **kwargs):
        self.pk = 1  # always the single settings row
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def document_address(self):
        """Address for business documents (PI, vouchers)."""
        return self.office_address or self.factory_address

    @property
    def factory_address_lines(self):
        return [line.strip() for line in self.factory_address.splitlines() if line.strip()]

    @property
    def contact_line(self):
        return '  ·  '.join(part for part in (
            f'Phone: {self.phone}' if self.phone else '',
            f'Email: {self.email}' if self.email else '',
        ) if part)
