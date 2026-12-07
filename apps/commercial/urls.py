from django.urls import path

from . import views

app_name = 'commercial'

urlpatterns = [
    # Proforma invoices
    path('pis/', views.pi_list, name='pi_list'),
    path('pis/add/<str:kind>/', views.add_pi, name='add_pi'),
    path('pis/<int:pk>/', views.pi_detail, name='pi_detail'),
    path('pis/<int:pk>/edit/', views.edit_pi, name='edit_pi'),
    path('pis/<int:pk>/status/', views.set_pi_status, name='set_pi_status'),
    path('pis/<int:pk>/print/', views.print_pi, name='print_pi'),

    # Letters of credit (documents here; the money actions stay in Accounting)
    path('lc/', views.lc_list, name='lc_list'),
    path('lc/add/', views.add_lc, name='add_lc'),
    path('lc/<int:pk>/', views.lc_detail, name='lc_detail'),
    path('lc/<int:pk>/edit/', views.edit_lc, name='edit_lc'),
]
